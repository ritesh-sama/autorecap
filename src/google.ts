// Google OAuth 2.0 (installed entirely through the deployed website) + Drive REST helpers.
//
// Scopes:
//   drive.readonly  — list/read the source folder the user picks
//   drive.file      — create the recap video + "AutoRecaps"/"AutoRecap Work" folders
//                     (needed for review mode; see README "Decisions")
//   youtube.upload  — upload the finished recap
// The refresh token is AES-256-GCM encrypted with a Worker secret before storage,
// and the short-lived access token is handed to the pipeline via /internal/google-token
// so raw Google tokens never appear in GitHub logs or workflow inputs.

import type { Env, Settings } from './types';
import { decryptSecret, encryptSecret } from './crypto';
import { getTokenRow, putTokenRow, deleteTokenRow } from './db';

export const SCOPES = [
  'https://www.googleapis.com/auth/drive.readonly',
  'https://www.googleapis.com/auth/drive.file',
  'https://www.googleapis.com/auth/youtube.upload',
].join(' ');

export interface DriveFile {
  id: string;
  name: string;
  size?: string;
  createdTime?: string;
  mimeType?: string;
}

// Per-isolate access-token cache (Workers isolates live ~minutes; good enough).
let tokenCache: { token: string; exp: number } | null = null;

/** Extract a Drive folder id from a pasted URL or bare id. */
export function parseFolderId(input: string): string | null {
  const s = (input || '').trim();
  if (!s) return null;
  const folderMatch = s.match(/\/folders\/([a-zA-Z0-9_-]{10,})/);
  if (folderMatch) return folderMatch[1];
  const dMatch = s.match(/\/d\/([a-zA-Z0-9_-]{10,})/);
  if (dMatch) return dMatch[1];
  if (/^[a-zA-Z0-9_-]{10,}$/.test(s)) return s;
  return null;
}

export function buildAuthUrl(env: Env, origin: string, state: string): string {
  const params = new URLSearchParams({
    client_id: env.GOOGLE_CLIENT_ID,
    redirect_uri: `${origin}/api/google/callback`,
    response_type: 'code',
    access_type: 'offline',
    prompt: 'consent',
    scope: SCOPES,
    state,
  });
  return `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`;
}

async function tokenRequest(env: Env, params: Record<string, string>) {
  const res = await fetch('https://oauth2.googleapis.com/token', {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      client_id: env.GOOGLE_CLIENT_ID,
      client_secret: env.GOOGLE_CLIENT_SECRET,
      ...params,
    }),
  });
  const body = (await res.json()) as Record<string, unknown>;
  if (!res.ok) {
    throw new Error(`token endpoint ${res.status}: ${body.error || res.statusText} ${body.error_description || ''}`);
  }
  return body as { access_token?: string; refresh_token?: string; expires_in?: number };
}

/** Exchange the authorization code (callback from the deployed site).
 *  Takes the origin so redirect_uri exactly matches the registered callback. */
export async function exchangeCodeForTokens(env: Env, code: string, origin: string): Promise<string | null> {
  const tok = await tokenRequest(env, {
    code,
    grant_type: 'authorization_code',
    redirect_uri: `${origin}/api/google/callback`,
  });
  if (tok.refresh_token) {
    const ct = await encryptSecret(env, tok.refresh_token);
    await putTokenRow(env.DB, 'google', ct);
    return tok.refresh_token;
  }
  // No refresh token returned (user previously consented without prompt=consent).
  return null;
}

export async function disconnectGoogle(env: Env): Promise<void> {
  tokenCache = null;
  await deleteTokenRow(env.DB, 'google');
}

export async function isGoogleConnected(env: Env): Promise<boolean> {
  return (await getTokenRow(env.DB, 'google')) !== null;
}

/** Short-lived access token (refreshes behind the scenes). */
export async function getAccessToken(env: Env): Promise<string | null> {
  const now = Math.floor(Date.now() / 1000);
  if (tokenCache && tokenCache.exp > now + 120) return tokenCache.token;
  const row = await getTokenRow(env.DB, 'google');
  if (!row) return null;
  try {
    const refresh = await decryptSecret(env, row.ciphertext);
    const tok = await tokenRequest(env, { refresh_token: refresh, grant_type: 'refresh_token' });
    if (!tok.access_token) return null;
    tokenCache = { token: tok.access_token, exp: now + (tok.expires_in || 3500) };
    return tok.access_token;
  } catch (e) {
    console.error('google token refresh failed:', e);
    return null;
  }
}

async function driveFetch(env: Env, url: string, init: RequestInit = {}): Promise<Response> {
  const token = await getAccessToken(env);
  if (!token) throw new Error('google_not_connected');
  const res = await fetch(url, {
    ...init,
    headers: { authorization: `Bearer ${token}`, ...(init.headers || {}) },
  });
  if (res.status === 401) {
    // Stale cache edge case: drop cache, refresh once, retry.
    tokenCache = null;
    const token2 = await getAccessToken(env);
    if (!token2) throw new Error('google_not_connected');
    return fetch(url, {
      ...init,
      headers: { authorization: `Bearer ${token2}`, ...(init.headers || {}) },
    });
  }
  return res;
}

/** Video files in a folder, oldest first (createdTime asc). */
export async function listDriveVideos(env: Env, folderId: string): Promise<DriveFile[]> {
  const q = encodeURIComponent(
    `'${folderId}' in parents and mimeType contains 'video/' and trashed = false`,
  );
  const fields = encodeURIComponent('files(id,name,size,createdTime,mimeType)');
  const url =
    `https://www.googleapis.com/drive/v3/files?q=${q}&orderBy=createdTime+asc&fields=${fields}` +
    `&pageSize=1000&supportsAllDrives=true&includeItemsFromAllDrives=true`;
  const res = await driveFetch(env, url);
  const body = (await res.json()) as { files?: DriveFile[]; error?: { message?: string } };
  if (!res.ok) throw new Error(`drive list failed: ${res.status} ${body.error?.message || ''}`);
  return body.files || [];
}

/** Metadata lookup — used to validate a pasted folder URL. */
export async function getDriveFile(env: Env, fileId: string): Promise<DriveFile | null> {
  const url =
    `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(fileId)}` +
    `?fields=id,name,mimeType,createdTime&supportsAllDrives=true`;
  const res = await driveFetch(env, url);
  if (res.status === 404) return null;
  const body = (await res.json()) as DriveFile & { error?: { message?: string } };
  if (!res.ok) throw new Error(`drive get failed: ${res.status} ${body.error?.message || ''}`);
  return body;
}

export const VIDEO_EXT_RE = /\.(mp4|mkv|mov|avi|webm|m4v|mpg|mpeg|ts|flv)$/i;
