// D1 access helpers: settings, jobs, token storage.

import type { Env, Job, JobStatus, Settings } from './types';
import { json } from './auth';

// ── Settings ────────────────────────────────────────────────────────────────

export const SETTINGS_KEYS = [
  'enabled',
  'recap_percent',
  'voice',
  'speed',
  'language',
  'privacy',
  'review_mode',
  'drive_folder_id',
  'recap_folder_id',
  'process_queue',
  'subtitles',
  'background_music',
  'duck_original',
  'llm_model',
  'split_mode',
] as const;

export const DEFAULT_SETTINGS: Settings = {
  enabled: '1',               // scheduler on/off
  recap_percent: '20',        // recap length = runtime × 20 %
  voice: 'cosette',           // Kyutai Pocket TTS voice (calm default — see README)
  speed: '1.0',               // narration speed multiplier 0.75–1.25
  language: 'en',             // narration / transcription language
  privacy: 'private',         // YouTube privacy: private | unlisted | public
  review_mode: '0',           // '1' = stop at awaiting_review, upload to Drive instead
  drive_folder_id: '',        // source folder (videos to recap)
  recap_folder_id: '',        // review-mode output folder; empty = app-created "AutoRecaps"
  process_queue: '0',         // '1' = start next queued file immediately when one finishes
  subtitles: '0',             // burn narration subtitles into the video
  background_music: '0',      // mix pipeline/assets/bgm.mp3 softly under narration
  duck_original: '0',         // '1' = keep original audio at 8 % under narration (else strip)
  llm_model: 'gemini-3.5-flash-lite',
  split_mode: 'auto',         // auto | off | always — chained runs when a job may exceed 6 h
};

export const VOICES: { id: string; label: string; note: string }[] = [
  { id: 'cosette', label: 'Cosette (default)', note: 'Expresso speaker — same voice Kyutai uses for its "calm" mood reference' },
  { id: 'eve', label: 'Eve', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'mary', label: 'Mary', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'fantine', label: 'Fantine', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'jane', label: 'Jane', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'anna', label: 'Anna', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'vera', label: 'Vera', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'alba', label: 'Alba', note: 'Alba MacKenna voice donation (CC BY 4.0)' },
  { id: 'george', label: 'George', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'michael', label: 'Michael', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'paul', label: 'Paul', note: 'VCTK corpus (CC BY 4.0)' },
  { id: 'jean', label: 'Jean', note: 'EARS dataset (CC BY-NC 4.0 — non-commercial)' },
];

export const LANGUAGES = [
  { id: 'en', label: 'English' },
  { id: 'fr', label: 'French' },
  { id: 'de', label: 'German' },
  { id: 'es', label: 'Spanish' },
  { id: 'pt', label: 'Portuguese' },
  { id: 'it', label: 'Italian' },
  { id: 'nl', label: 'Dutch' },
  { id: 'auto', label: 'Auto-detect (transcription only)' },
];

export const LLM_MODELS = [
  { id: 'gemini-3.5-flash-lite', label: 'Gemini 3.5 Flash-Lite (recommended, free tier ~500 req/day)' },
  { id: 'gemini-3.1-flash-lite', label: 'Gemini 3.1 Flash-Lite (free tier)' },
  { id: 'gemini-2.5-flash-lite', label: 'Gemini 2.5 Flash-Lite (free tier)' },
  { id: 'gemini-3.8-flash', label: 'Gemini 3.8 Flash (free tier, ~20 req/day — tight)' },
];

export async function getSettings(db: D1Database): Promise<Settings> {
  const rows = await db.prepare('SELECT key, value FROM settings').all<{ key: string; value: string }>();
  const out: Settings = { ...DEFAULT_SETTINGS };
  for (const r of rows.results || []) out[r.key] = r.value;
  return out;
}

export async function setSettings(db: D1Database, patch: Settings): Promise<void> {
  const stmt = db.prepare(
    'INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value',
  );
  const keys = Object.keys(patch).filter((k) =>
    (SETTINGS_KEYS as readonly string[]).includes(k),
  );
  await db.batch(keys.map((k) => stmt.bind(k, patch[k])));
}

// ── Jobs ────────────────────────────────────────────────────────────────────

const JOB_COLUMNS = [
  'status', 'stage', 'progress', 'message', 'error', 'github_run_url', 'youtube_url',
  'drive_recap_file_id', 'drive_recap_url', 'drive_thumb_file_id',
  'title', 'description', 'tags', 'script_json', 'attempt',
  'started_at', 'finished_at',
] as const;

export function jobToJson(job: Job): Record<string, unknown> {
  let tags: unknown = null;
  let script: unknown = null;
  try { tags = job.tags ? JSON.parse(job.tags) : null; } catch { tags = null; }
  try { script = job.script_json ? JSON.parse(job.script_json) : null; } catch { script = null; }
  const { tags: _t, script_json: _s, ...rest } = job;
  return { ...rest, tags, script };
}

export async function getJob(db: D1Database, id: string): Promise<Job | null> {
  return db.prepare('SELECT * FROM jobs WHERE id = ?').bind(id).first<Job>();
}

export async function listJobs(db: D1Database, limit = 100): Promise<Job[]> {
  const res = await db
    .prepare('SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?')
    .bind(limit)
    .all<Job>();
  return res.results || [];
}

export interface JobPatch {
  status?: JobStatus;
  stage?: string | null;
  progress?: number;
  message?: string | null;
  error?: string | null;
  github_run_url?: string | null;
  youtube_url?: string | null;
  drive_recap_file_id?: string | null;
  drive_recap_url?: string | null;
  drive_thumb_file_id?: string | null;
  title?: string | null;
  description?: string | null;
  tags?: string | null;
  script_json?: string | null;
  attempt?: number;
  started_at?: string | null;
  finished_at?: string | null;
}

export async function updateJob(
  db: D1Database,
  id: string,
  patch: JobPatch,
): Promise<Job | null> {
  const sets: string[] = [];
  const binds: unknown[] = [];
  for (const [k, v] of Object.entries(patch)) {
    if (!(JOB_COLUMNS as readonly string[]).includes(k)) continue;
    sets.push(`${k} = ?`);
    binds.push(v);
  }
  if (sets.length === 0) return getJob(db, id);
  sets.push('updated_at = ?');
  binds.push(new Date().toISOString());
  binds.push(id);
  await db.prepare(`UPDATE jobs SET ${sets.join(', ')} WHERE id = ?`).bind(...binds).run();
  return getJob(db, id);
}

export interface InsertJobInput {
  id: string;
  fileId: string;
  fileName: string;
}

/** Returns the inserted job, or null if a job for this file already exists (race). */
export async function insertJob(db: D1Database, input: InsertJobInput): Promise<Job | null> {
  const now = new Date().toISOString();
  try {
    await db
      .prepare(
        `INSERT INTO jobs (id, file_id, file_name, status, progress, attempt, created_at, updated_at)
         VALUES (?, ?, ?, 'queued', 0, 0, ?, ?)`,
      )
      .bind(input.id, input.fileId, input.fileName, now, now)
      .run();
  } catch (e) {
    const msg = String(e);
    if (msg.includes('UNIQUE') || msg.includes('constraint')) return null;
    throw e;
  }
  return getJob(db, input.id);
}

/** Videos uploaded to YouTube today (UTC) — enforces the ~6 uploads/day quota. */
export async function uploadsToday(db: D1Database): Promise<number> {
  const res = await db
    .prepare(
      `SELECT COUNT(*) AS c FROM jobs
       WHERE youtube_url IS NOT NULL
         AND substr(COALESCE(finished_at, updated_at), 1, 10) = date('now')`,
    )
    .first<{ c: number }>();
  return res?.c ?? 0;
}

// ── Encrypted token storage ─────────────────────────────────────────────────

export async function getTokenRow(db: D1Database, key: string) {
  return db
    .prepare('SELECT key, ciphertext, updated_at FROM tokens WHERE key = ?')
    .bind(key)
    .first<{ key: string; ciphertext: string; updated_at: string }>();
}

export async function putTokenRow(db: D1Database, key: string, ciphertext: string): Promise<void> {
  await db
    .prepare(
      `INSERT INTO tokens (key, ciphertext, updated_at) VALUES (?, ?, ?)
       ON CONFLICT(key) DO UPDATE SET ciphertext = excluded.ciphertext, updated_at = excluded.updated_at`,
    )
    .bind(key, ciphertext, new Date().toISOString())
    .run();
}

export async function deleteTokenRow(db: D1Database, key: string): Promise<void> {
  await db.prepare('DELETE FROM tokens WHERE key = ?').bind(key).run();
}

export { json };
