-- AutoRecap D1 schema
-- Apply with: wrangler d1 migrations apply autorecap --remote

-- Jobs queue: one row per source file picked up from Google Drive.
CREATE TABLE IF NOT EXISTS jobs (
  id                    TEXT PRIMARY KEY NOT NULL,
  file_id               TEXT NOT NULL,          -- Google Drive file id (unique per source video)
  file_name             TEXT NOT NULL,
  status                TEXT NOT NULL DEFAULT 'queued',
    -- queued | running | awaiting_review | completed | failed | cancelled | upload_failed_quota
  stage                 TEXT,                  -- current pipeline stage
  progress              INTEGER NOT NULL DEFAULT 0,   -- 0..100
  message               TEXT,                  -- human-readable progress note
  error                 TEXT,                  -- failure message (terminal states)
  github_run_url        TEXT,                  -- Actions run link (reported by the pipeline)
  youtube_url           TEXT,                  -- final YouTube URL (completed)
  drive_recap_file_id   TEXT,                  -- review mode: recap video in Drive
  drive_recap_url       TEXT,                  -- shareable Drive link for the recap video
  drive_thumb_file_id   TEXT,                  -- review mode: thumbnail in Drive
  title                 TEXT,                  -- generated YouTube title
  description           TEXT,                  -- generated YouTube description
  tags                  TEXT,                  -- JSON array of tag strings
  script_json           TEXT,                  -- JSON {sections:[{text,movie_start,movie_end,label?}], word_count}
  attempt               INTEGER NOT NULL DEFAULT 0,
  created_at            TEXT NOT NULL,
  updated_at            TEXT NOT NULL,
  started_at            TEXT,                  -- first "running" report (7h stuck timer starts here)
  finished_at           TEXT                   -- terminal timestamp (used for daily upload quota)
);

-- One job per Drive file: the scheduler must never create a second job for the same file.
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_file_id ON jobs(file_id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_finished ON jobs(finished_at);

-- Key/value settings store (single-admin dashboard settings).
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY NOT NULL,
  value TEXT NOT NULL
);

-- Encrypted OAuth tokens (AES-256-GCM ciphertext, key lives in a Worker secret).
-- ciphertext format: "<base64 iv>.<base64 ciphertext+tag>"
CREATE TABLE IF NOT EXISTS tokens (
  key        TEXT PRIMARY KEY NOT NULL,   -- e.g. 'google'
  ciphertext TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
