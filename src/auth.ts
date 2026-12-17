// Single-admin authentication: password login → HMAC-signed session cookie.
// (Cloudflare Access can be layered on top instead — see README.)

import type { Env } from './types';
import { signValue, timingSafeEqualStr, verifyValue } from './crypto';

export const SESSION_COOKIE = 'ar_session';
export const OAUTH_COOKIE = 'ar_oauth';
const SESSION_TTL_SECONDS = 7 * 24 * 3600; // 7 days
const OAUTH_STATE_TTL_SECONDS = 10 * 60;   // 10 minutes

export function json(data: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(data), {
    headers: { 'content-type': 'application/json; charset=utf-8', ...(init.headers || {}) },
    ...init,
  });
}

export function unauthorized(): Response {
  return json({ error: 'unauthorized' }, { status: 401 });
}

export function parseCookies(request: Request): Record<string, string> {
  const out: Record<string, string> = {};
  const header = request.headers.get('cookie');
  if (!header) return out;
  for (const part of header.split(';')) {
    const idx = part.indexOf('=');
    if (idx === -1) continue;
    const k = part.slice(0, idx).trim();
    const v = part.slice(idx + 1).trim();
    if (k) out[k] = v;
  }
  return out;
}

function cookieString(name: string, value: string, maxAge: number): string {
  const attrs = `${name}=${value}; Path=/; Max-Age=${maxAge}; HttpOnly; SameSite=Lax; Secure`;
  return maxAge <= 0 ? `${name}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax; Secure` : attrs;
}

export function setSessionCookie(session: string): string {
  return cookieString(SESSION_COOKIE, session, SESSION_TTL_SECONDS);
}

export function clearSessionCookie(): string {
  return cookieString(SESSION_COOKIE, '', 0);
}

/** Build a signed session value: "<exp unix seconds>.<hmac>" */
export async function makeSession(env: Env): Promise<string> {
  const exp = Math.floor(Date.now() / 1000) + SESSION_TTL_SECONDS;
  const sig = await signValue(env.SESSION_SECRET, `sess:${exp}`);
  return `${exp}.${sig}`;
}

export async function isValidSession(env: Env, value: string | undefined): Promise<boolean> {
  if (!value) return false;
  const [expStr, sig] = value.split('.');
  const exp = Number(expStr);
  if (!exp || !sig || exp < Math.floor(Date.now() / 1000)) return false;
  return verifyValue(env.SESSION_SECRET, `sess:${exp}`, sig);
}

export async function requireAuth(request: Request, env: Env): Promise<boolean> {
  const cookies = parseCookies(request);
  return isValidSession(env, cookies[SESSION_COOKIE]);
}

/** Signed, short-lived OAuth state value bound to a random nonce. */
export async function makeOauthState(env: Env): Promise<{ state: string; cookie: string }> {
  const exp = Math.floor(Date.now() / 1000) + OAUTH_STATE_TTL_SECONDS;
  const nonce = b64FromBytes(crypto.getRandomValues(new Uint8Array(16)));
  const sig = await signValue(env.SESSION_SECRET, `oauth:${exp}:${nonce}`);
  const state = `${exp}.${nonce}.${sig}`;
  return { state, cookie: cookieString(OAUTH_COOKIE, state, OAUTH_STATE_TTL_SECONDS) };
}

export async function verifyOauthState(
  env: Env,
  request: Request,
  state: string | null,
): Promise<boolean> {
  if (!state) return false;
  const cookieState = parseCookies(request)[OAUTH_COOKIE];
  if (!cookieState || cookieState !== state) return false;
  const [expStr, nonce, sig] = state.split('.');
  const exp = Number(expStr);
  if (!exp || !nonce || !sig || exp < Math.floor(Date.now() / 1000)) return false;
  return verifyValue(env.SESSION_SECRET, `oauth:${exp}:${nonce}`, sig);
}

export function clearOauthCookie(): string {
  return cookieString(OAUTH_COOKIE, '', 0);
}

/** Original site origin, honoring the Pages proxy's X-Forwarded-Origin header. */
export function siteOrigin(request: Request, env: Env): string {
  const fwd = request.headers.get('x-forwarded-origin');
  if (fwd) return fwd;
  if (env.SITE_URL) return env.SITE_URL;
  return new URL(request.url).origin;
}

// Local helper (avoids importing crypto.ts b64 for a single use).
function b64FromBytes(bytes: Uint8Array): string {
  let s = '';
  for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
  return btoa(s);
}

/** Login handler: verify password, set session cookie. */
export async function handleLogin(request: Request, env: Env): Promise<Response> {
  let body: { password?: string } = {};
  try {
    body = await request.json();
  } catch {
    return json({ error: 'bad request' }, { status: 400 });
  }
  const password = body.password || '';
  if (!password || !timingSafeEqualStr(password, env.ADMIN_PASSWORD)) {
    // Small constant delay to blunt trivial brute force (single-admin tool).
    await new Promise((r) => setTimeout(r, 400));
    return json({ error: 'invalid password' }, { status: 401 });
  }
  const session = await makeSession(env);
  return json(
    { ok: true },
    { headers: { 'set-cookie': setSessionCookie(session) } },
  );
}

export async function handleLogout(): Promise<Response> {
  return json({ ok: true }, { headers: { 'set-cookie': clearSessionCookie() } });
}
