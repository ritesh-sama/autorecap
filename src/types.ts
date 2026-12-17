// Shared types for the AutoRecap API Worker.

export interface Env {
  // Bindings
  DB: D1Database;
  // Non-secret vars (wrangler.toml [vars])
  GITHUB_OWNER?: string;
  GITHUB_REPO?: string;
  GITHUB_WORKFLOW?: string;
  CRON_EXPR?: string;
  SCHEDULE_DISPLAY?: string;
  SITE_URL?: string;          // optional: canonical dashboard origin (overrides request origin)
  // Secrets (wrangler secret put ...)
  ADMIN_PASSWORD: string;
  SESSION_SECRET: string;
  TOKEN_ENCRYPTION_KEY: string;
  PIPELINE_SECRET: string;
  GOOGLE_CLIENT_ID: string;
  GOOGLE_CLIENT_SECRET: string;
  GH_ACTIONS_TOKEN: string;
}

export type JobStatus =
  | 'queued'
  | 'running'
  | 'awaiting_review'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'upload_failed_quota';

export const TERMINAL_STATUSES: JobStatus[] = [
  'completed',
  'failed',
  'cancelled',
  'awaiting_review',
  'upload_failed_quota',
];

export interface Job {
  id: string;
  file_id: string;
  file_name: string;
  status: JobStatus;
  stage: string | null;
  progress: number;
  message: string | null;
  error: string | null;
  github_run_url: string | null;
  youtube_url: string | null;
  drive_recap_file_id: string | null;
  drive_recap_url: string | null;
  drive_thumb_file_id: string | null;
  title: string | null;
  description: string | null;
  tags: string | null;       // JSON array string
  script_json: string | null; // JSON object string
  attempt: number;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Settings {
  [key: string]: string;
}

export interface TickResult {
  dispatched?: boolean;
  job_id?: string;
  skipped?: string;
  detail?: string;
  error?: string;
}
