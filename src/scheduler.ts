// Scheduler: one entry point (tick) used by the Cron Trigger, the "Run now"
// button, and the post-job continuation hook.
//
// Rules implemented here:
//  • Never dispatch more than one GitHub Actions run at a time.
//  • Never start a new job while another is queued or running.
//  • Pick the OLDEST video in the Drive folder that has no job row yet.
//  • Enforce the ~6 uploads/day YouTube quota before starting anything that
//    will upload (new jobs + upload_failed_quota retries).
//  • Detect stuck jobs: running > 7 h → failed; queued > 6 h → failed.

import type { Env, Job, TickResult } from './types';
import { getSettings, insertJob, getJob, updateJob, uploadsToday } from './db';
import { listDriveVideos, getAccessToken, VIDEO_EXT_RE, isGoogleConnected } from './google';
import { dispatchWorkflow } from './github';

export const DAILY_UPLOAD_LIMIT = 6;
const RUNNING_STUCK_MS = 7 * 3600 * 1000; // 7 hours
const QUEUED_STUCK_MS = 6 * 3600 * 1000;  // 6 hours

async function failStuckJobs(env: Env): Promise<void> {
  const now = Date.now();
  const runningCutoff = new Date(now - RUNNING_STUCK_MS).toISOString();
  const queuedCutoff = new Date(now - QUEUED_STUCK_MS).toISOString();

  const stuckRunning = await env.DB.prepare(
    "SELECT id FROM jobs WHERE status = 'running' AND started_at IS NOT NULL AND started_at < ?",
  )
    .bind(runningCutoff)
    .all<{ id: string }>();
  for (const r of stuckRunning.results || []) {
    await updateJob(env.DB, r.id, {
      status: 'failed',
      stage: 'timeout',
      error: 'Stuck: job was running for more than 7 hours (likely hit the GitHub Actions 6-hour limit).',
      finished_at: new Date().toISOString(),
    });
    console.log('marked stuck running job failed:', r.id);
  }

  const stuckQueued = await env.DB.prepare(
    "SELECT id FROM jobs WHERE status = 'queued' AND updated_at < ?",
  )
    .bind(queuedCutoff)
    .all<{ id: string }>();
  for (const r of stuckQueued.results || []) {
    await updateJob(env.DB, r.id, {
      status: 'failed',
      error: 'Dispatch lost: job stayed queued for over 6 hours with no Actions run reporting in.',
      finished_at: new Date().toISOString(),
    });
    console.log('marked stuck queued job failed:', r.id);
  }
}

async function anyBusy(env: Env): Promise<Job | null> {
  return env.DB.prepare(
    "SELECT * FROM jobs WHERE status IN ('queued', 'running') ORDER BY created_at ASC LIMIT 1",
  ).first<Job>();
}

async function dispatchNewRun(
  env: Env,
  job: Job,
  stage: string,
): Promise<void> {
  await dispatchWorkflow(env, {
    file_id: job.file_id,
    job_id: job.id,
    stage: stage || '',
  });
}

/**
 * Core scheduler tick. `force` = manual "Run now" (bypasses the enabled switch
 * but still respects busy/quota rules).
 */
export async function tick(env: Env, opts: { force?: boolean } = {}): Promise<TickResult> {
  const settings = await getSettings(env.DB);

  if (!opts.force && settings.enabled !== '1') {
    return { skipped: 'scheduler_disabled' };
  }

  await failStuckJobs(env);

  // Rule: never more than one run in flight.
  const busy = await anyBusy(env);
  if (busy) return { skipped: 'busy', job_id: busy.id };

  // Rule: daily YouTube upload quota (~6/day on free/default projects).
  const uploads = await uploadsToday(env.DB);
  if (uploads >= DAILY_UPLOAD_LIMIT) {
    return { skipped: 'upload_quota', detail: `${uploads}/${DAILY_UPLOAD_LIMIT} uploads used today (UTC)` };
  }

  // A previous upload that hit YouTube's quota gets first refusal today.
  const quotaFailed = await env.DB.prepare(
    "SELECT * FROM jobs WHERE status = 'upload_failed_quota' ORDER BY updated_at ASC LIMIT 1",
  ).first<Job>();
  if (quotaFailed) {
    try {
      await updateJob(env.DB, quotaFailed.id, {
        status: 'queued',
        stage: 'upload',
        error: null,
        message: 'Re-dispatched for upload (previous attempt hit the YouTube upload quota).',
        started_at: null,
        finished_at: null,
        attempt: quotaFailed.attempt + 1,
      });
      const fresh = await getJob(env.DB, quotaFailed.id);
      if (fresh) await dispatchNewRun(env, fresh, 'upload');
      return { dispatched: true, job_id: quotaFailed.id, detail: 'quota_retry' };
    } catch (e) {
      await updateJob(env.DB, quotaFailed.id, {
        status: 'failed',
        error: `Re-dispatch failed: ${String(e).slice(0, 300)}`,
        finished_at: new Date().toISOString(),
      });
      return { error: String(e) };
    }
  }

  // Google + folder must be configured.
  if (!(await isGoogleConnected(env)) || !(await getAccessToken(env))) {
    return { skipped: 'google_not_connected' };
  }
  const folderId = settings.drive_folder_id;
  if (!folderId) return { skipped: 'no_drive_folder' };

  let files;
  try {
    files = await listDriveVideos(env, folderId);
  } catch (e) {
    return { error: `drive list failed: ${String(e).slice(0, 300)}` };
  }

  // Oldest first; skip anything that already has a job row (any status) so a
  // failed file is never auto-looped — Retry is a manual action.
  const seen = await env.DB.prepare('SELECT file_id FROM jobs').all<{ file_id: string }>();
  const seenSet = new Set((seen.results || []).map((r) => r.file_id));
  const next = files.find((f) => VIDEO_EXT_RE.test(f.name) && !seenSet.has(f.id));
  if (!next) return { skipped: 'queue_empty' };

  const jobId = crypto.randomUUID();
  const job = await insertJob(env.DB, { id: jobId, fileId: next.id, fileName: next.name });
  if (!job) return { skipped: 'already_exists' };

  try {
    await dispatchNewRun(env, job, '');
    console.log('dispatched job', job.id, 'for file', next.name);
    return { dispatched: true, job_id: job.id };
  } catch (e) {
    await updateJob(env.DB, job.id, {
      status: 'failed',
      error: String(e).slice(0, 500),
      finished_at: new Date().toISOString(),
    });
    return { error: String(e) };
  }
}
