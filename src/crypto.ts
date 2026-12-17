// Crypto helpers: AES-256-GCM token encryption + HMAC-signed cookies.
// Keys come exclusively from Worker secrets — never from code.

import type { Env } from './types';

export function b64FromBytes(bytes: Uint8Array): string {
  let s = '';
  for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
  return btoa(s);
}

export function bytesFromB64(s: string): Uint8Array {
  const bin = atob(s);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function b64UrlFromBytes(bytes: Uint8Array): string {
  return b64FromBytes(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function aesKey(env: Env): Promise<CryptoKey> {
  return crypto.subtle.importKey(
    'raw',
    bytesFromB64(env.TOKEN_ENCRYPTION_KEY),
    { name: 'AES-GCM' },
    false,
    ['encrypt', 'decrypt'],
  );
}

/** Encrypt a secret for D1 storage → "<b64 iv>.<b64 ciphertext>" */
export async function encryptSecret(env: Env, plaintext: string): Promise<string> {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const ct = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv },
    await aesKey(env),
    new TextEncoder().encode(plaintext),
  );
  return `${b64FromBytes(iv)}.${b64FromBytes(new Uint8Array(ct))}`;
}

/** Decrypt a value previously stored by encryptSecret. Throws on tampering. */
export async function decryptSecret(env: Env, blob: string): Promise<string> {
  const [ivB64, ctB64] = blob.split('.');
  if (!ivB64 || !ctB64) throw new Error('malformed ciphertext');
  const pt = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: bytesFromB64(ivB64) },
    await aesKey(env),
    bytesFromB64(ctB64),
  );
  return new TextDecoder().decode(pt);
}

async function hmacB64(secret: string, data: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    'raw',
    new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  const sig = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(data));
  return b64UrlFromBytes(new Uint8Array(sig));
}

export async function signValue(secret: string, value: string): Promise<string> {
  return hmacB64(secret, value);
}

/** Constant-time-ish signature comparison. */
export async function verifyValue(
  secret: string,
  value: string,
  signature: string,
): Promise<boolean> {
  const expect = await hmacB64(secret, value);
  if (expect.length !== signature.length) return false;
  let diff = 0;
  for (let i = 0; i < expect.length; i++) diff |= expect.charCodeAt(i) ^ signature.charCodeAt(i);
  return diff === 0;
}

/** Compare two strings in constant time (for password / shared-secret checks). */
export function timingSafeEqualStr(a: string, b: string): boolean {
  const ab = new TextEncoder().encode(a);
  const bb = new TextEncoder().encode(b);
  const len = Math.max(ab.length, bb.length);
  let diff = ab.length ^ bb.length;
  for (let i = 0; i < len; i++) diff |= (ab[i] ?? 0) ^ (bb[i] ?? 0);
  return diff === 0;
}
