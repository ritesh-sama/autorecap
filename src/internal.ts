// Internal endpoints for the pipeline running in GitHub Actions.
// Protected by the X-Pipeline-Secret header (shared GitHub/Cloudflare secret).

import type { Env, Job, JobStatus } from './types';
import { json } from './auth';
import { timingSafeEqualStr } from './crypto';
import { getJob, getSettings, updateJob, JobPatch } from './db';
import { getAccessToken } from './google';
import { dispatchWorkflow } from './github';
import { tick } from './scheduler';
import { TERMINAL_STATUSES } from './types';

function checkPipelineSecret(request: Request, env: Env): boolean {
  const got = request.headers.get('x-pipeline-secret') || '';
  return !!got && timingSafeEqualStr(got, env.PIPELINE_SECRET);
}

interface StatusPayload {
  status?: JobStatus;
  stage?: string;
  progress?: number;
  message?: string;
  error?: string;
  run_url?: string;
  result?: {
    script?: unknown;
    title?: string;
    description?: string;
    tags?: string[];
    youtube_url?: string;
    drive_recap_file_id?: string;
    drive_recap_url?: string;
    drive_thumb_file_id?: string;
    next_stage?: string; // chained (split-mode) dispatch request
  };
}

export async function handleInternal(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  path: string,
): Promise<Response> {
  if (!checkPipelineSecret(request, env)) {
    return json({ error: 'bad pipeline secret' }, { status: 401 });
  }

  // GET /internal/google-token — short-lived access token; the refresh token
  // never leaves Cloudflare and never appears in GitHub logs.
  if (path === '/internal/google-token' && request.method === 'GET') {
    const token = await getAccessToken(env);
    if (!token) return json({ error: 'google_not_connected' }, { status: 404 });
    return json({ access_token: token, expires_in: 3000 });
  }

  // GET /internal/jobs/:id/config — job row + settings for the pipeline.
  const cfgMatch = path.match(/^\/internal\/jobs\/([^/]+)\/config$/);
  if (cfgMatch && request.method === 'GET') {
    const job = await getJob(env.DB, cfgMatch[1]);
    if (!job) return json({ error: 'job not found' }, { status: 404 });
    const settings = await getSettings(env.DB);
    return json({ job, settings });
  }

  // POST /internal/jobs/:id/status
  const m = path.match(/^\/internal\/jobs\/([^/]+)\/status$/);
  if (m && request.method === 'POST') {
    const job = await getJob(env.DB, m[1]);
    if (!job) return json({ error: 'job not found' }, { status: 404 });

    let payload: StatusPayload;
    try {
      payload = (await request.json()) as StatusPayload;
    } catch {
      return json({ error: 'bad json' }, { status: 400 });
    }

    // A cancelled job ignores late reports from the still-running Actions run.
    if (job.status === 'cancelled' && payload.status !== undefined && payload.status !== 'cancelled') {
      return json({ ok: true, ignored: true, status: job.status });
    }

    const patch: JobPatch = {};
    if (payload.stage !== undefined) patch.stage = String(payload.stage).slice(0, 40);
    if (payload.progress !== undefined) {
      patch.progress = Math.max(0, Math.min(100, Math.round(payload.progress)));
    }
    if (payload.message !== undefined) patch.message = String(payload.message).slice(0, 500);
    if (payload.error !== undefined) patch.error = payload.error ? String(payload.error).slice(0, 1000) : null;
    if (payload.run_url) patch.github_run_url = String(payload.run_url).slice(0, 300);

    const r = payload.result;
    if (r) {
      if (r.script !== undefined) patch.script_json = JSON.stringify(r.script);
      if (r.title !== undefined) patch.title = String(r.title).slice(0, 200);
      if (r.description !== undefined) patch.description = String(r.description).slice(0, 6000);
      if (r.tags !== undefined) patch.tags = JSON.stringify(r.tags);
      if (r.youtube_url !== undefined) patch.youtube_url = r.youtube_url || null;
      if (r.drive_recap_file_id !== undefined) patch.drive_recap_file_id = r.drive_recap_file_id || null;
      if (r.drive_recap_url !== undefined) patch.drive_recap_url = r.drive_recap_url || null;
      if (r.drive_thumb_file_id !== undefined) patch.drive_thumb_file_id = r.drive_thumb_file_id || null;
    }

    if (payload.status) {
      patch.status = payload.status;
      if (payload.status === 'running' && !job.started_at) {
        patch.started_at = new Date().toISOString();
      }
      if ((TERMINAL_STATUSES as string[]).includes(payload.status)) {
        patch.finished_at = new Date().toISOString();
        patch.progress = payload.status === 'completed' ? 100 : (patch.progress ?? job.progress);
      }
    }

    const updated = await updateJob(env.DB, job.id, patch);
    if (!updated) return json({ error: 'update failed' }, { status: 500 });

    // Split mode: pipeline asks the Worker to chain the next run.
    if (r?.next_stage && payload.status === 'running') {
      try {
        await dispatchWorkflow(env, {
          file_id: updated.file_id,
          job_id: updated.id,
          stage: r.next_stage,
        });
        await updateJob(env.DB, updated.id, {
          stage: r.next_stage,
          message: `Chained run dispatched (stage=${r.next_stage}).`,
        });
      } catch (e) {
        await updateJob(env.DB, updated.id, {
          status: 'failed',
          error: `Chained dispatch failed: ${String(e).slice(0, 400)}`,
          finished_at: new Date().toISOString(),
        });
      }
    }

    // Finished (any terminal state) → maybe start the next queued file now.
    const finishedLike =
      payload.status && (TERMINAL_STATUSES as string[]).includes(payload.status);
    if (finishedLike) {
      const settings = await env.DB.prepare("SELECT value FROM settings WHERE key = 'process_queue'")
        .first<{ value: string }>();
      if (settings?.value === '1') {
        ctx.waitUntil(tick(env).catch((e) => console.error('continuation tick failed', e)));
      }
    }

    return json({ ok: true, status: updated.status });
  }

  return json({ error: 'not found' }, { status: 404 });
}
