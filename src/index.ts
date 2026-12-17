// AutoRecap API Worker entrypoint: HTTP router + Cron Trigger.

import type { Env } from './types';
import { json } from './auth';
import { handleApi } from './api';
import { handleInternal } from './internal';
import { tick } from './scheduler';

async function route(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;

  if (path === '/healthz') return json({ ok: true });

  if (path.startsWith('/internal/')) {
    return handleInternal(request, env, ctx, path);
  }
  if (path.startsWith('/api/')) {
    return handleApi(request, env, ctx, path);
  }

  // The dashboard lives on Cloudflare Pages; this Worker only serves the API.
  return json(
    {
      service: 'autorecap-api',
      hint: 'Dashboard is served by Cloudflare Pages; use /api/* here.',
    },
    { status: 404 },
  );
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    try {
      return await route(request, env, ctx);
    } catch (e) {
      console.error('unhandled error:', e);
      return json({ error: 'internal error', detail: String(e).slice(0, 300) }, { status: 500 });
    }
  },

  // Cron Trigger — fires daily at the crons schedule in wrangler.toml.
  async scheduled(_event: ScheduledEvent, env: Env, ctx: ExecutionContext): Promise<void> {
    ctx.waitUntil(
      tick(env)
        .then((r) => console.log('scheduler tick:', JSON.stringify(r)))
        .catch((e) => console.error('scheduler tick failed:', e)),
    );
  },
};
