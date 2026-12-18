// Public dashboard API. Everything except login requires a signed session cookie;
// the Pages proxy forwards /api/* to this Worker on the same browser origin.

import type { Env, Job, Settings } from './types';
import {
  json,
  unauthorized,
  requireAuth,
  handleLogin,
  handleLogout,
  makeOauthState,
  verifyOauthState,
  clearOauthCookie,
  siteOrigin,
} from './auth';
import {
  getSettings,
  setSettings,
  getJob,
  listJobs,
  updateJob,
  jobToJson,
  uploadsToday,
  SETTINGS_KEYS,
  VOICES,
  LANGUAGES,
  LLM_MODELS,
} from './db';
import {
  buildAuthUrl,
  exchangeCodeForTokens,
  disconnectGoogle,
  isGoogleConnected,
  resolveDriveSource,
  parseFolderId,
} from './google';
import { cancelWorkflowRun, dispatchWorkflow } from './github';
import { tick, DAILY_UPLOAD_LIMIT } from './scheduler';

const JOB_BUSY_STATES = ['queued', 'running'];

async function requireAuthed(request: Request, env: Env): Promise<Response | null> {
  return (await requireAuth(request, env)) ? null : unauthorized();
}

// ── Settings helpers ────────────────────────────────────────────────────────

function validateSettingsPatch(patch: Record<string, unknown>): { ok: true; clean: Settings } | { ok: false; error: string } {
  const clean: Settings = {};
  for (const [k, v] of Object.entries(patch)) {
    if (!(SETTINGS_KEYS as readonly string[]).includes(k)) continue;
    const s = String(v);
    switch (k) {
      case 'recap_percent': {
        const n = Number(s);
        if (!Number.isFinite(n) || n < 5 || n > 60) return { ok: false, error: 'recap_percent must be 5–60' };
        clean[k] = String(Math.round(n));
        break;
      }
      case 'speed': {
        const n = Number(s);
        if (!Number.isFinite(n) || n < 0.75 || n > 1.25) return { ok: false, error: 'speed must be 0.75–1.25' };
        clean[k] = n.toFixed(2);
        break;
      }
      case 'privacy':
        if (!['private', 'unlisted', 'public'].includes(s)) return { ok: false, error: 'invalid privacy' };
        clean[k] = s;
        break;
      case 'voice':
        if (!VOICES.some((v) => v.id === s)) return { ok: false, error: 'unknown voice' };
        clean[k] = s;
        break;
      case 'language':
        if (!LANGUAGES.some((l) => l.id === s)) return { ok: false, error: 'unknown language' };
        clean[k] = s;
        break;
      case 'llm_model':
        if (!LLM_MODELS.some((m) => m.id === s)) return { ok: false, error: 'unknown llm_model' };
        clean[k] = s;
        break;
      case 'split_mode':
        if (!['auto', 'off', 'always'].includes(s)) return { ok: false, error: 'split_mode must be auto|off|always' };
        clean[k] = s;
        break;
      case 'enabled':
      case 'review_mode':
      case 'process_queue':
      case 'subtitles':
      case 'background_music':
      case 'duck_original':
        if (!['0', '1'].includes(s)) return { ok: false, error: `${k} must be 0 or 1` };
        clean[k] = s;
        break;
      case 'drive_folder_id':
      case 'recap_folder_id': {
        if (s === '') { clean[k] = ''; break; }
        const id = parseFolderId(s);
        if (!id) return { ok: false, error: k === 'drive_folder_id' ? 'Enter a Drive video or folder link or ID.' : 'Enter a review folder link or ID.' };
        clean[k] = id;
        break;
      }
      default:
        clean[k] = s.slice(0, 300);
    }
  }
  return { ok: true, clean };
}

async function settingsPayload(env: Env) {
  const [settings, uploads, google] = await Promise.all([
    getSettings(env.DB),
    uploadsToday(env.DB),
    isGoogleConnected(env),
  ]);
  return {
    settings,
    schedule: { cron: env.CRON_EXPR || '0 2 * * *', display: env.SCHEDULE_DISPLAY || '02:00 UTC daily' },
    google: { connected: google },
    uploads_today: uploads,
    quota: DAILY_UPLOAD_LIMIT,
    voices: VOICES,
    languages: LANGUAGES,
    llm_models: LLM_MODELS,
  };
}

// ── Job guards ──────────────────────────────────────────────────────────────

async function anyBusyJob(env: Env): Promise<Job | null> {
  return env.DB.prepare(
    "SELECT * FROM jobs WHERE status IN ('queued','running') LIMIT 1",
  ).first<Job>();
}

async function quotaFull(env: Env): Promise<{ full: boolean; uploads: number }> {
  const uploads = await uploadsToday(env.DB);
  return { full: uploads >= DAILY_UPLOAD_LIMIT, uploads };
}

// ── Router ──────────────────────────────────────────────────────────────────

export async function handleApi(
  request: Request,
  env: Env,
  _ctx: ExecutionContext,
  path: string,
): Promise<Response> {
  const url = new URL(request.url);
  const method = request.method;

  // ── Auth endpoints (no session required) ──
  if (path === '/api/login' && method === 'POST') return handleLogin(request, env);
  if (path === '/api/logout' && method === 'POST') return handleLogout();

  // OAuth start/callback are session-verified via the signed state cookie.
  if (path === '/api/google/auth' && method === 'GET') {
    const authed = await requireAuth(request, env);
    if (!authed) return unauthorized();
    const origin = siteOrigin(request, env);
    const { state, cookie } = await makeOauthState(env);
    return new Response(null, {
      status: 302,
      headers: { location: buildAuthUrl(env, origin, state), 'set-cookie': cookie },
    });
  }
  if (path === '/api/google/callback' && method === 'GET') {
    const origin = siteOrigin(request, env);
    const code = url.searchParams.get('code');
    const state = url.searchParams.get('state');
    const err = url.searchParams.get('error');
    const stateOk = await verifyOauthState(env, request, state);
    if (!stateOk) {
      return new Response(null, {
        status: 302,
        headers: { location: `${origin}/?google_error=invalid_state`, 'set-cookie': clearOauthCookie() },
      });
    }
    if (err) {
      return new Response(null, {
        status: 302,
        headers: {
          location: `${origin}/?google_error=${encodeURIComponent(err)}`,
          'set-cookie': clearOauthCookie(),
        },
      });
    }
    if (!code) {
      return new Response(null, {
        status: 302,
        headers: { location: `${origin}/?google_error=no_code`, 'set-cookie': clearOauthCookie() },
      });
    }
    try {
      const rt = await exchangeCodeForTokens(env, code, origin);
      if (!rt) {
        return new Response(null, {
          status: 302,
          headers: {
            location: `${origin}/?google_error=${encodeURIComponent('no refresh token returned — revoke access at myaccount.google.com and try again')}`,
            'set-cookie': clearOauthCookie(),
          },
        });
      }
      return new Response(null, {
        status: 302,
        headers: { location: `${origin}/?google=connected`, 'set-cookie': clearOauthCookie() },
      });
    } catch (e) {
      return new Response(null, {
        status: 302,
        headers: {
          location: `${origin}/?google_error=${encodeURIComponent(String(e).slice(0, 200))}`,
          'set-cookie': clearOauthCookie(),
        },
      });
    }
  }

  // Everything below requires the session cookie.
  const guard = await requireAuthed(request, env);
  if (guard) return guard;

  // ── Me ──
  if (path === '/api/me' && method === 'GET') {
    const settings = await getSettings(env.DB);
    const [uploads, google] = await Promise.all([uploadsToday(env.DB), isGoogleConnected(env)]);
    return json({
      authed: true,
      google: { connected: google },
      schedule: { cron: env.CRON_EXPR || '0 2 * * *', display: env.SCHEDULE_DISPLAY || '02:00 UTC daily' },
      uploads_today: uploads,
      quota: DAILY_UPLOAD_LIMIT,
      setup_complete: google && !!settings.drive_folder_id,
      warning:
        'Only process content you own or have the rights to. Recaps of copyrighted films can receive Content ID claims or copyright strikes on YouTube.',
    });
  }

  // ── Jobs ──
  if (path === '/api/jobs' && method === 'GET') {
    const limit = Math.min(200, Number(url.searchParams.get('limit')) || 100);
    const jobs = await listJobs(env.DB, limit);
    return json({ jobs: jobs.map(jobToJson) });
  }

  const jobMatch = path.match(/^\/api\/jobs\/([^/]+)$/);
  if (jobMatch && method === 'GET') {
    const job = await getJob(env.DB, jobMatch[1]);
    if (!job) return json({ error: 'not found' }, { status: 404 });
    return json({ job: jobToJson(job) });
  }

  // Edit title/description/tags/script while in review mode.
  if (jobMatch && method === 'PUT') {
    const job = await getJob(env.DB, jobMatch[1]);
    if (!job) return json({ error: 'not found' }, { status: 404 });
    if (job.status !== 'awaiting_review') {
      return json({ error: 'edits are only allowed while a job is awaiting review' }, { status: 409 });
    }
    let body: Record<string, unknown>;
    try {
      body = await request.json();
    } catch {
      return json({ error: 'bad json' }, { status: 400 });
    }
    const patch: Record<string, string | null> = {};
    if (body.title !== undefined) {
      const t = String(body.title).trim();
      if (!t || t.length > 100) return json({ error: 'title must be 1–100 chars' }, { status: 400 });
      patch.title = t;
    }
    if (body.description !== undefined) {
      const d = String(body.description);
      if (d.length > 5000) return json({ error: 'description max 5000 chars' }, { status: 400 });
      patch.description = d;
    }
    if (body.tags !== undefined) {
      if (!Array.isArray(body.tags)) return json({ error: 'tags must be an array' }, { status: 400 });
      const tags = body.tags.map((t) => String(t).slice(0, 30)).slice(0, 20);
      patch.tags = JSON.stringify(tags);
    }
    if (body.script !== undefined) {
      const script = body.script as { sections?: unknown };
      if (!script || !Array.isArray(script.sections) || script.sections.length === 0) {
        return json({ error: 'script.sections must be a non-empty array' }, { status: 400 });
      }
      patch.script_json = JSON.stringify(script);
    }
    const updated = await updateJob(env.DB, job.id, patch as never);
    return json({ job: jobToJson(updated as Job) });
  }

  const retryMatch = path.match(/^\/api\/jobs\/([^/]+)\/retry$/);
  if (retryMatch && method === 'POST') {
    const job = await getJob(env.DB, retryMatch[1]);
    if (!job) return json({ error: 'not found' }, { status: 404 });
    if (JOB_BUSY_STATES.includes(job.status)) return json({ error: 'job is already active' }, { status: 409 });
    if (!['failed', 'cancelled', 'upload_failed_quota'].includes(job.status)) {
      return json({ error: `cannot retry from status ${job.status}` }, { status: 409 });
    }
    const busy = await anyBusyJob(env);
    if (busy) return json({ error: `another job is active (${busy.file_name})` }, { status: 409 });
    const stage = job.status === 'upload_failed_quota' ? 'upload' : '';
    if (stage === 'upload') {
      const q = await quotaFull(env);
      if (q.full) return json({ error: `daily upload quota reached (${q.uploads}/6) — try again tomorrow` }, { status: 409 });
    }
    await updateJob(env.DB, job.id, {
      status: 'queued',
      stage: stage || null,
      error: null,
      message: 'Manual retry requested.',
      progress: 0,
      started_at: null,
      finished_at: null,
      attempt: job.attempt + 1,
    });
    try {
      await dispatchWorkflow(env, { file_id: job.file_id, job_id: job.id, stage });
    } catch (e) {
      await updateJob(env.DB, job.id, {
        status: 'failed',
        error: String(e).slice(0, 500),
        finished_at: new Date().toISOString(),
      });
      return json({ error: String(e) }, { status: 502 });
    }
    return json({ ok: true });
  }

  const cancelMatch = path.match(/^\/api\/jobs\/([^/]+)\/cancel$/);
  if (cancelMatch && method === 'POST') {
    const job = await getJob(env.DB, cancelMatch[1]);
    if (!job) return json({ error: 'not found' }, { status: 404 });
    if (!['queued', 'running', 'awaiting_review'].includes(job.status)) {
      return json({ error: `cannot cancel from status ${job.status}` }, { status: 409 });
    }
    await updateJob(env.DB, job.id, {
      status: 'cancelled',
      error: null,
      message: 'Cancelled from dashboard.',
      finished_at: new Date().toISOString(),
    });
    let cancelledRun = false;
    if (job.github_run_url) cancelledRun = await cancelWorkflowRun(env, job.github_run_url);
    return json({ ok: true, cancelled_run: cancelledRun });
  }

  const approveMatch = path.match(/^\/api\/jobs\/([^/]+)\/approve$/);
  if (approveMatch && method === 'POST') {
    const job = await getJob(env.DB, approveMatch[1]);
    if (!job) return json({ error: 'not found' }, { status: 404 });
    if (job.status !== 'awaiting_review') {
      return json({ error: 'job is not awaiting review' }, { status: 409 });
    }
    const busy = await anyBusyJob(env);
    if (busy) return json({ error: `another job is active (${busy.file_name})` }, { status: 409 });
    const q = await quotaFull(env);
    if (q.full) return json({ error: `daily upload quota reached (${q.uploads}/6) — approve tomorrow` }, { status: 409 });
    await updateJob(env.DB, job.id, {
      status: 'queued',
      stage: 'upload',
      error: null,
      message: 'Approved — dispatching YouTube upload.',
      progress: 95,
      started_at: null,
      finished_at: null,
      attempt: job.attempt + 1,
    });
    try {
      await dispatchWorkflow(env, { file_id: job.file_id, job_id: job.id, stage: 'upload' });
    } catch (e) {
      await updateJob(env.DB, job.id, {
        status: 'failed',
        error: String(e).slice(0, 500),
        finished_at: new Date().toISOString(),
      });
      return json({ error: String(e) }, { status: 502 });
    }
    return json({ ok: true });
  }

  const rejectMatch = path.match(/^\/api\/jobs\/([^/]+)\/reject$/);
  if (rejectMatch && method === 'POST') {
    const job = await getJob(env.DB, rejectMatch[1]);
    if (!job) return json({ error: 'not found' }, { status: 404 });
    if (job.status !== 'awaiting_review') {
      return json({ error: 'job is not awaiting review' }, { status: 409 });
    }
    await updateJob(env.DB, job.id, {
      status: 'cancelled',
      message: 'Rejected in review.',
      finished_at: new Date().toISOString(),
    });
    return json({ ok: true });
  }

  // ── Run now / settings / drive ──
  if (path === '/api/run-now' && method === 'POST') {
    const result = await tick(env, { force: true });
    return json(result, { status: result.error ? 502 : 200 });
  }

  if (path === '/api/settings' && method === 'GET') {
    return json(await settingsPayload(env));
  }

  if (path === '/api/settings' && method === 'PUT') {
    let body: Record<string, unknown>;
    try {
      body = await request.json();
    } catch {
      return json({ error: 'bad json' }, { status: 400 });
    }
    const patchIn = (body.settings || {}) as Record<string, unknown>;
    const v = validateSettingsPatch(patchIn);
    if (v.ok === false) return json({ error: v.error }, { status: 400 });
    try {
      if (v.clean.drive_folder_id || v.clean.recap_folder_id) {
        const current = await getSettings(env.DB);
        if (v.clean.drive_folder_id && v.clean.drive_folder_id !== current.drive_folder_id)
          await resolveDriveSource(env, v.clean.drive_folder_id);
        if (v.clean.recap_folder_id && v.clean.recap_folder_id !== current.recap_folder_id)
          await resolveDriveSource(env, v.clean.recap_folder_id, true);
      }
    } catch (e) { return json({ error: String(e) }, { status: 400 }); }
    await setSettings(env.DB, v.clean);
    return json(await settingsPayload(env));
  }

  if (path === '/api/drive/validate' && method === 'GET') {
    const id = parseFolderId(url.searchParams.get('folder') || '');
    if (!id) return json({ ok: false, error: 'Enter a Drive video or folder link or ID.' }, { status: 400 });
    try {
      const { file, kind } = await resolveDriveSource(env, id);
      return json({ ok: true, id: file.id, name: file.name, kind });
    } catch (e) {
      return json({ ok: false, error: String(e).slice(0, 200) }, { status: 502 });
    }
  }

  if (path === '/api/google/disconnect' && method === 'POST') {
    await disconnectGoogle(env);
    return json({ ok: true });
  }

  return json({ error: 'not found' }, { status: 404 });
}
