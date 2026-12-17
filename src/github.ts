// GitHub Actions control: dispatch workflow_dispatch runs and cancel them.
// Uses a fine-grained PAT stored as the GH_ACTIONS_TOKEN Worker secret.

import type { Env } from './types';

function apiBase(env: Env): string {
  const owner = env.GITHUB_OWNER || '';
  const repo = env.GITHUB_REPO || '';
  return `https://api.github.com/repos/${owner}/${repo}`;
}

function headers(env: Env): Record<string, string> {
  return {
    'User-Agent': 'AutoRecap-Worker',
    authorization: `Bearer ${env.GH_ACTIONS_TOKEN}`,
    accept: 'application/vnd.github+json',
    'x-github-api-version': '2022-11-28',
    'content-type': 'application/json',
  };
}

export interface DispatchInputs {
  file_id: string;
  job_id: string;
  stage?: string; // '' | download | tts | visuals | upload | ...
}

/**
 * Dispatch exactly one recap.yml run. Throws with the GitHub error text on failure
 * so the scheduler can mark the job failed instead of leaving it queued forever.
 */
export async function dispatchWorkflow(env: Env, inputs: DispatchInputs): Promise<void> {
  if (!env.GH_ACTIONS_TOKEN) throw new Error('Set GH_ACTIONS_TOKEN in Cloudflare Worker secrets before starting a job.');
  const workflow = env.GITHUB_WORKFLOW || 'recap.yml';
  const url = `${apiBase(env)}/actions/workflows/${workflow}/dispatches`;
  const payload = {
    ref: 'main',
    inputs: {
      file_id: inputs.file_id,
      job_id: inputs.job_id,
      stage: inputs.stage || '',
    },
  };
  const res = await fetch(url, {
    method: 'POST',
    headers: headers(env),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const text = (await res.text()).slice(0, 300);
    throw new Error(`github dispatch failed: ${res.status} ${text}`);
  }
}

/** Best-effort cancel of a run given its web URL (…/actions/runs/123456). */
export async function cancelWorkflowRun(env: Env, runUrl: string): Promise<boolean> {
  const m = runUrl.match(/\/actions\/runs\/(\d+)/);
  if (!m) return false;
  try {
    const res = await fetch(`${apiBase(env)}/actions/runs/${m[1]}/cancel`, {
      method: 'POST',
      headers: headers(env),
    });
    return res.ok || res.status === 409; // 409 = already completed/cancelled
  } catch (e) {
    console.error('cancel run failed:', e);
    return false;
  }
}
