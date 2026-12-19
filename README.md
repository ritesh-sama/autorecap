# 🎬 AutoRecap

**Fully automated movie/series recap videos — free tiers only, nothing runs on your computer.**

Drop a film or episode into a Google Drive folder. Once a day (or on demand) the
system picks up the oldest unprocessed file, understands the story, writes an
accurate ~20 % recap script, narrates it with a calm Kyutai voice, edits a recap
video from the actual footage, generates title/description/tags/thumbnail, and
uploads it to your YouTube channel. A web dashboard shows status, settings and a
review gate.

```
Google Drive folder (you drop videos here)
        │
        ▼
Cloudflare Worker ── Cron Trigger (default 02:00 UTC, changeable in wrangler.toml)
  • lists Drive files (oldest first), creates ONE job, dispatches ONE Actions run
  • D1: jobs queue + settings + AES-GCM-encrypted Google refresh token
  • enforces: never 2 runs at once · never start while another is running ·
    stuck detection (running > 7 h → failed) · ~6 uploads/day quota
        │  workflow_dispatch(file_id, job_id, stage)
        ▼
GitHub Actions (ubuntu-latest, CPU, timeout 350 min, concurrency: 1 run)
  pipeline.py: DOWNLOAD → PROBE → TRANSCRIBE → SCENES → UNDERSTAND → SCRIPT
               → TTS → VISUALS → ASSEMBLE → METADATA → UPLOAD → FINISH
        │  status callbacks (X-Pipeline-Secret)      │ Google access token
        ▼                                            ▼
Worker /internal/*  ◄────────────────────────►  /internal/google-token
        │                                        (refresh token never leaves
        ▼                                         Cloudflare, never in logs)
Cloudflare Pages dashboard  ── /api/* proxy ──►  same Worker (one origin)
```

---

## 🚀 Quick deploy (from the zip)

Cloudflare's dashboard no longer accepts raw Worker uploads, so the zip ships
**`deploy.sh`** — one command that does the entire Cloudflare side for you:

```bash
unzip autorecap.zip && cd autorecap
./deploy.sh        # needs Node.js 18+ only — nothing else to install
```

It creates + migrates the D1 database, generates the secrets (password,
session key, encryption key, pipeline secret), patches your GitHub repo
coordinates into `wrangler.toml`, deploys the API/scheduler Worker, then
creates + deploys the Pages dashboard and wires it to the Worker — finally
printing your exact remaining checklist (Google redirect URI, GitHub
secrets/vars). Google Cloud and GitHub setup is inherently in-browser and
takes ~10 minutes; full steps are in [Setup](#setup).

**No terminal at all?** Deploy 100% from browser tabs with
[DEPLOY_BROWSER.md](DEPLOY_BROWSER.md): it uses the bundled
`tools/github-upload.html` page (creates your GitHub repo from the zip,
including the hidden `.github/` workflow that GitHub's drag-and-drop upload
refuses) and Cloudflare Workers Builds, which redeploys on every push to
`main`. Note that Cloudflare's **Pages → Upload** drag-and-drop *cannot* host
this project — it only ingests static assets (it rejects `wrangler.toml` as
"unknown") and never builds Workers, cron triggers, or D1.

---

## Table of contents

1. [Quick deploy](#-quick-deploy-from-the-zip) · 2. [Key decisions](#key-decisions) · 3. [Repo layout](#repo-layout) ·
4. [Setup](#setup) · 5. [Using it](#using-it) · 6. [Pipeline stage reference](#pipeline-stage-reference) ·
7. [Worker API reference](#worker-api-reference) · 8. [Secrets inventory](#secrets-inventory) ·
9. [Legal & platform safeguards](#legal--platform-safeguards) · 10. [Free-tier limits](#free-tier-limits--troubleshooting) ·
11. [Local development](#local-development)

---

## Key decisions

Every non-obvious choice, documented as requested:

| Decision | Choice | Why |
|---|---|---|
| **TTS model** | **Kyutai Pocket TTS** (`pip install pocket-tts`, HF `kyutai/pocket-tts`, Jan 2026) | The task allows the 1.6B model *only if feasible on CPU*. Kyutai's `kyutai/tts-1.6b-en_fr` (delayed-streams-modeling) targets GPU class hardware — its model card assumes a <24 GB GPU for full precision, and on a CPU-only Actions runner a 15–25 min narration would collide with the 6-hour cap alongside ffmpeg/Whisper/scene work. Pocket TTS is Kyutai's own CPU model: ~100 M params (English 6-layer distilled), **~6× realtime on CPU**, verified Python API (`TTSModel.load_model()` → `get_state_for_audio_prompt(voice)` → `generate_audio()`). It sits behind the `pipeline/tts.py` interface, so swapping back (e.g. to the 1.6B on a GPU runner) is one class. A stub `KyutaiDSMTTS16B` documents the exact moshi-based API for that future swap. |
| **Default voice** | `cosette` | Her source clip is speaker **ex04** from the Expresso dataset — the *same speaker* Kyutai uses for the published **"calm" mood voice** (HF `simanlaci/pocket-tts-mood-voices`: `calm.safetensors ← expresso/ex04-ex02_calm_002`). 11 more voices from `kyutai/tts-voices` (VCTK/CC-BY, donations/CC0, Expresso/EARS) are selectable in Settings. Note: `cosette`/`jean` derive from CC BY-NC (non-commercial) recordings — fine for a personal channel, swap to a CC-BY voice if you monetize (license links on the [tts-voices card](https://huggingface.co/kyutai/tts-voices)). |
| **Speaking speed** | `atempo` post-filter (0.75–1.25×, default 1.00) + script pace | Pocket TTS has no native rate parameter. `atempo` is pitch-preserving; each section clip is tempo-adjusted then loudness-normalized (`loudnorm I=-16`) *before* concatenation so section durations stay exact for the visuals stage. Calm feel comes from voice choice + 140 wpm script budget + optional 0.95× setting. |
| **LLM** | **Gemini `gemini-3.5-flash-lite`** (free tier, ~15 RPM / ~500 req/day), behind `pipeline/llm/` | `gemini-2.5-flash` was shut down on 2026-12-01; Flash-Lite is the free tier with enough daily headroom (~90 calls for a 2 h film vs 500/day). Requests are paced ≥ 4.5 s apart with exponential backoff on 429/5xx. A full **provider abstraction** (`BaseProvider.generate/generate_json`) lets you set `LLM_PROVIDER=ollama` + `OLLAMA_URL`/`OLLAMA_MODEL` repo variables to swap in a local model with zero code changes. |
| **OAuth scopes** | `drive.readonly` + **`drive.file`** + `youtube.upload` | Task says "Drive read-only" — but review mode must *write* the finished video to a Drive folder, which read-only cannot do. `drive.file` (create/open only files this app touches) is the minimal write scope; it's used solely for the app-created `AutoRecaps` / `AutoRecap Work` folders and recap uploads. Documented here as the deliberate deviation. |
| **OAuth flow** | 100 % through the deployed site (`Connect Google` button → Worker → Google consent → `/api/google/callback`) | No local scripts anywhere. Redirect URI is derived from the site origin (the Pages proxy forwards `X-Forwarded-Origin`). Refresh token is AES-256-GCM encrypted (key = Worker secret) in D1; the pipeline only ever receives a short-lived access token from `GET /internal/google-token`. |
| **Auth** | Single-admin password → HMAC-signed session cookie (7 days) | Zero extra services on the free tier. Cloudflare Access (free for up to 50 users) can be layered in front instead — see *Local development*. Password compare is constant-time with a 400 ms delay. |
| **Split mode (6-hour safety)** | Boundaries `script → tts` and `tts → visuals`; `split_mode` setting: `auto` (chain only if elapsed analysis > **45 min**), `always`, `off` | Typical budget: analysis 10–30 min (Gemini-paced), TTS 5–15 min (Pocket TTS ≈ 4–6× realtime), render 20–60 min (1080p `veryfast` ≈ 1–2× realtime) → a single run usually finishes in 1–2 h. The 45-min auto threshold trips only when a long/scene-heavy film threatens the cap; chained runs exchange state via a JSON **work bundle** + `narration.wav` in the app-owned `AutoRecap Work` Drive folder (plus always written after `script`/`tts` for crash recovery). |
| **YouTube privacy** | Default **`private`** | YouTube restricts unaudited API projects to private uploads (and historically forced it; Google has been relaxing this, but private is the only assumption that's always safe). The audit to unlock public uploads is free — steps below. The dashboard shows this next to the selector. |
| **Upload quota** | Scheduler refuses to start anything that would exceed **6 uploads/day**; `upload_failed_quota` jobs get first refusal tomorrow | Matches the practical default YouTube upload budget and the task's requirement. |
| **Dashboard hosting** | Cloudflare **Pages** (static + `functions/api/[[path]].js` proxy) → **service binding or `API_BASE_URL` fetch** → the Worker | Keeps `/api/*` on the *same browser origin* as the site, so the session cookie and OAuth redirects work with zero CORS. The proxy uses `redirect: 'manual'` so Google's 302s pass through untouched. |
| **Review transport** | Finished video + thumbnail uploaded to Drive (`AutoRecaps` folder or your own), metadata + script in D1; Approve dispatches `stage=upload` which pulls the video back from Drive | GitHub's free artifact storage (~500 MB) can't be trusted with a 0.5–1 GB recap; Drive (your quota) is the reliable hand-off, and it doubles as a human-viewable preview. |
| **Thumbnail** | Strongest mid-film captioned frame + Pillow text overlay (1280×720, DejaVu bold, gradient scrim, "AI-NARRATED RECAP" tag) | No extra API needed; frame choice comes free from the scene-captioning stage. |
| **Subtitles** | Off by default (burn-in is an opt-in toggle) | Burning requires a full re-encode of the final pass; stream-copy keeps assembly fast. |
| **Original audio** | Stripped by default; optional duck-to-8 % (`duck_original`) | Recap voice clarity first; the toggle keeps atmosphere when you want it. |

---

## Repo layout

```
autorecap/
├── README.md                     ← you are here
├── wrangler.toml                 API Worker: routes, D1 binding, cron trigger
├── migrations/0001_init.sql      jobs · settings · tokens (D1 schema)
├── src/                          Cloudflare Worker (TypeScript, no build step)
│   ├── index.ts                  router + scheduled() handler
│   ├── api.ts                    public dashboard API (session-auth)
│   ├── internal.ts               pipeline API (X-Pipeline-Secret)
│   ├── scheduler.ts              queue picking, quota, stuck detection, dispatch
│   ├── google.ts                 OAuth + Drive REST helpers
│   ├── github.ts                 workflow_dispatch / cancel
│   ├── auth.ts · crypto.ts       login, HMAC cookies, AES-GCM tokens
│   ├── db.ts                     D1 helpers, settings defaults, voice list
│   └── types.ts
├── dashboard/                    Cloudflare Pages project
│   ├── wrangler.toml             pages_build_output_dir + API_BASE_URL var
│   ├── functions/api/[[path]].js /api/* proxy (service binding or fetch)
│   └── public/index.html         self-contained SPA (login, jobs, detail, settings)
├── pipeline/                     runs on GitHub Actions (Python 3.11)
│   ├── pipeline.py               orchestrator (stages, chaining, review, errors)
│   ├── report_failure.py         always-run safety-net reporter
│   ├── config.py · ctx.py · status.py · util.py · srt.py · gdrive.py
│   ├── tts.py                    ← TTS interface + Pocket TTS backend + voice list
│   ├── llm/                      provider abstraction: gemini.py, ollama.py, base.py
│   ├── requirements.txt
│   └── stages/                   download probe transcribe scenes understand
│                                 script tts_stage visuals assemble metadata upload
├── .github/workflows/recap.yml   workflow_dispatch(file_id, job_id, stage)
├── .dev.vars                     local wrangler dev secrets (gitignored, fake values)
└── .gitignore
```

---

## Setup

Everything below happens in web UIs / CLI on a **server-side** project — never on
your personal machine as a runtime. (Installing `wrangler` once to deploy from a
terminal is setup, not operation; you can also deploy via the Cloudflare/GitHub
dashboards once connected.)

### 0. Prerequisites (all free)

- Cloudflare account (Workers free tier: 100 k req/day, 1 k cron invocations/day)
- GitHub account (Actions free tier: 2,000 min/month public repos — one recap
  ≈ 30–90 min)
- Google account (Drive + YouTube)

### 1. Google Cloud — one-time (~10 min, all in the browser)

1. <https://console.cloud.google.com/> → create project **AutoRecap**.
2. **APIs & Services → Library** → enable **Google Drive API** and
   **YouTube Data API v3**.
3. **APIs & Services → OAuth consent screen**
   - User type **External**, publishing status **In production** is *not*
     required — **External / Testing** works (add your Google account as a
     *Test user*; refresh tokens for test users last until you reset them).
   - Scopes: add `.../auth/drive.readonly`, `.../auth/drive.file`,
     `.../auth/youtube.upload`.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**
   - Type **Web application**.
   - Authorized redirect URI — add the dashboard callback **after you know the
     Pages URL** (step 3), it is:
     `https://<your-pages-domain>/api/google/callback`
   - Save the **Client ID** and **Client secret**.
5. **Optional but recommended — free YouTube audit for public uploads** (see
   [safeguards](#legal--platform-safeguards)): in the YouTube API Services
   console (<https://console.cloud.google.com/apis/credentials?project=_> →
   *Configure consent screen* / *Audit* section, or the form linked from the
   API error page) request an API audit. It is free; until approved, uploads
   are limited to **private** — which is our default anyway.

Also create a Gemini key for the free tier: <https://aistudio.google.com/apikey>.

### 2. GitHub — the pipeline

1. Create a **public** repo (free Actions minutes on public repos) and push
   this project to `main`.
2. **Settings → Secrets and variables → Actions**
   - *Secrets*: `PIPELINE_SECRET` (generate: `openssl rand -hex 32`),
     `GEMINI_API_KEY` (from AI Studio).
   - *Variables*: `WORKER_URL` = `https://autorecap-api.<your-subdomain>.workers.dev`
     (fill after step 3 — you can create the Worker first), optional
     `LLM_PROVIDER` (`gemini` default / `ollama`), `OLLAMA_URL`, `OLLAMA_MODEL`.
3. **Settings → Developer settings → Personal access tokens → Fine-grained**
   - new token, **Repository access: only this repo**, Permissions:
     **Actions: Read and write** → save as `GH_ACTIONS_TOKEN` (Cloudflare
     secret in step 3). This lets the Worker dispatch workflow runs.

### 3. Cloudflare — API Worker + database

```bash
# from the repo root
npx wrangler d1 create autorecap
#   → paste the returned database_id into wrangler.toml

# edit wrangler.toml [vars]: GITHUB_OWNER / GITHUB_REPO to your repo

npx wrangler d1 migrations apply autorecap --remote   # creates jobs/settings/tokens

# secrets (each prompts for a value):
npx wrangler secret put ADMIN_PASSWORD            # your dashboard password
npx wrangler secret put SESSION_SECRET            # openssl rand -hex 32
npx wrangler secret put TOKEN_ENCRYPTION_KEY      # openssl rand -base64 32
npx wrangler secret put PIPELINE_SECRET           # same value as the GitHub secret!
npx wrangler secret put GOOGLE_CLIENT_ID
npx wrangler secret put GOOGLE_CLIENT_SECRET
npx wrangler secret put GH_ACTIONS_TOKEN          # PAT from step 2.3

npx wrangler deploy                              # → autorecap-api.<sub>.workers.dev
```

**Changing the schedule:** edit the two marked spots in `wrangler.toml` — the
`[triggers] crons` string (UTC, 5-field) and `SCHEDULE_DISPLAY` — then
`npx wrangler deploy`. Default: `0 2 * * *` = **02:00 UTC daily**.

### 4. Cloudflare Pages — the dashboard

```bash
cd dashboard
# set API_BASE_URL in wrangler.toml to the Worker URL from step 3
npx wrangler pages project create autorecap-dashboard
npx wrangler pages deploy
# → https://autorecap-dashboard.pages.dev  (or your custom domain)
```

Then add `https://autorecap-dashboard.pages.dev/api/google/callback` as the
redirect URI in the Google OAuth client (step 1.4).

*Optional:* replace the `API_BASE_URL` var with a service binding (lower
latency) — snippet is in `dashboard/wrangler.toml`.

### 5. First run

1. Open the dashboard → sign in with `ADMIN_PASSWORD`.
2. **Connect Google** → consent screen → back on the site, you should see
   *Google ✓*.
3. Settings → paste your Drive **source folder** URL → **Validate** → Save.
   (Optional: review mode, voice, %, privacy, “process whole queue”.)
4. Drop a video (plus optional `movie.srt` subtitles with the same name) into
   the folder → **Run now**.

---

## Using it

| Action | Where | Behavior |
|---|---|---|
| **Run now** | Jobs page | Runs the exact scheduler logic manually (still respects busy/quota rules; bypasses the enabled toggle). |
| **Daily schedule** | cron | Picks the *oldest* Drive video with **no job row yet** (any status counts as “seen”, so failures never auto-loop), creates one job, dispatches exactly one Actions run. |
| **Retry** | job row/detail | Re-dispatches a `failed`/`cancelled`/`upload_failed_quota` job (upload-only retry when the quota was the problem). Blocked while another job is active. |
| **Cancel** | job row/detail | Marks `cancelled` and best-effort cancels the Actions run; late pipeline reports are ignored. |
| **Review mode** | Settings toggle | Pipeline stops at `awaiting_review`: video + thumbnail land in Drive (`AutoRecaps` or your folder), dashboard shows **Approve / Reject** and editable title/description/tags/script. Approve dispatches `stage=upload` (quota-checked). |
| **Back-to-back queue** | Settings toggle | When any job reaches a terminal state, the Worker immediately runs the scheduler again instead of waiting for the next cron tick. |
| **Stuck jobs** | automatic | `running` > 7 h → `failed` (the Actions cap is 6 h); `queued` > 6 h → `failed` (“dispatch lost”). |

### Split mode (long films)

If analysis alone exceeds **45 minutes** (`auto`) — or always, if set to
`always` — the pipeline uploads its work bundle to the `AutoRecap Work` Drive
folder and asks the Worker to dispatch a chained run:

| Boundary | Chained run starts at | State passed |
|---|---|---|
| after `script` | `tts` | bundle: probe + transcript + scenes + outline + script |
| after `tts` | `visuals` | bundle + `narration.wav` (re-uploaded) |

Valid `stage` inputs for manual/programmatic dispatch: `""` (full), `download`,
`tts`, `visuals`, `upload`. `assemble`/`metadata` are redirected to `visuals`
because section clips only exist locally. Set `split_mode=off` to force single
runs (only safe if you're confident the job fits in 6 h).

---

## Pipeline stage reference

Every stage reports `{stage, progress, message}` to the Worker before it runs
and is **idempotent** (skipped when its output already exists), so a re-dispatch
never double-moves state. Progress map: download 5 → probe 10 → transcribe 20 →
scenes 35 → understand 45 → script 55 → tts 65 → visuals 80 → assemble 85 →
metadata 90 → upload 95 → completed 100.

| # | Stage | What happens | Free-tier notes |
|---|---|---|---|
| 1 | **DOWNLOAD** | Streams the file via Drive API `alt=media`; also downloads a sibling `<name>.srt` if present. Reports byte progress. | — |
| 2 | **PROBE** | `ffprobe` runtime → `target = runtime × recap_percent`; `target_words = minutes × 140`. | — |
| 3 | **TRANSCRIBE** | `.srt` if present, else `faster-whisper` **small / int8 / vad_filter** on 16 kHz mono extracted audio (model cached by the workflow). | model cached via `actions/cache` |
| 4 | **SCENES** | 480p proxy → **PySceneDetect ContentDetector** (threshold 27); <3 cuts → 25 s interval fallback; capped at 350 scenes (even stride); one 640 px keyframe per scene at scene midpoint; captions in **batches of 6 images** with Gemini vision, paced/backed off inside the provider. | ≤ ~60 vision calls |
| 5 | **UNDERSTAND** | Transcript → **10-min chunks** → per-chunk JSON (summary, characters, timestamped events, emotional beats) → **hierarchical merge** (≤4 per call) until one outline. Context can never overflow regardless of runtime. | ~15 calls |
| 6 | **SCRIPT** | JSON `sections[{text, movie_start, movie_end, label?}]`, hook intro + closing, calm tone, plot-faithful. **Validated**: shape, time bounds, total words within **±10 %** of target; regenerates with corrective feedback (≤3 attempts). | 1–3 calls |
| 7 | **TTS** | Section-by-section Kyutai Pocket TTS (calm voice) → `atempo` (if speed ≠ 1) → `loudnorm -16 LUFS` → exact per-section durations → concat → `narration.wav`. Voice/model loaded once per job. | CPU ~4–6× realtime |
| 8 | **VISUALS** | Per section: rank overlapping scenes by **TF-IDF cosine(section text, caption)** (even-spacing fallback), cut clips summing to that section's narration duration, uniform encode **1080p/30 fps `veryfast`** (2-second benchmark → auto-fallback **720p**), original audio stripped or ducked to 8 %. Frames deleted at stage end. | disk-safe, deletes as it goes |
| 9 | **ASSEMBLE** | Concat section clips (`-c copy`) → mix narration (+ optional `assets/bgm.mp3` at 12 %, optional narration-subtitle burn-in which re-encodes) → `+faststart` → **verify final length within ±10 % of target** (else the job fails with a clear message) → **deletes the source file**. | keeps peak disk ≈ source + final |
| 10 | **METADATA** | Gemini → title (**< 70 chars**, minimal spoilers), hook, 10–15 tags; description assembled from hook + **spoiler warning + chapter timestamps + guaranteed AI-voice disclosure**; Pillow thumbnail (strongest mid-film frame, 1280×720, text overlay). | 1–2 calls |
| 11a | **REVIEW branch** | *(review_mode=1)* video + thumbnail → Drive recap folder, metadata/script → D1, status `awaiting_review`, job ends. | — |
| 11b | **UPLOAD** | Access token from Worker → **resumable** `videos.insert` (8 MB chunks) with `privacyStatus`, `containsSyntheticMedia: true` (+ a `videos.update` follow-up because insert sometimes doesn't stick the flag), thumbnail set with backoff, category *Film & Animation*. Quota errors → `upload_failed_quota` (exit 0, retried next day). | ≤ 6 uploads/day enforced upstream |
| 12 | **FINISH** | Reports the YouTube URL + all result fields; Worker optionally chains the next queued file (`process_queue`). Any exception reports `failed` + exact stage + message; `report_failure.py` (workflow `if: always() && failure()`) catches hard crashes (OOM/install/timeout). | — |

**Disk budget (≈14 GB runner):** source deleted at end of `assemble`; scene
frames at end of `visuals`; per-section clips as soon as each section is
concatenated; audio extract deleted after transcription; work proxies deleted
after detection. Peak ≈ source + final + narration.

---

## Worker API reference

### Dashboard API (session cookie required)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/login` · `/api/logout` | password session |
| `GET` | `/api/me` | auth + google + schedule + quota + warning |
| `GET` | `/api/jobs?limit=` | job list (parsed script/tags) |
| `GET` | `/api/jobs/:id` | job detail |
| `PUT` | `/api/jobs/:id` | edit title/description/tags/script *(only in `awaiting_review`)* |
| `POST` | `/api/jobs/:id/retry` · `/cancel` · `/approve` · `/reject` | controls, all guarded (busy/quota/status) |
| `POST` | `/api/run-now` | manual scheduler tick |
| `GET`/`PUT` | `/api/settings` | settings + schedule + voices/languages/models + quota |
| `GET` | `/api/drive/validate?folder=` | accept pasted URL or id, verify folder |
| `GET` | `/api/google/auth` → `/api/google/callback` | OAuth 2.0 (on-site) |
| `POST` | `/api/google/disconnect` | drop encrypted refresh token |

### Internal API (`X-Pipeline-Secret` header required)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/internal/jobs/:id/status` | `{status?, stage?, progress?, message?, error?, run_url?, result?}` — result may carry `script/title/description/tags/youtube_url/drive ids/next_stage` (next_stage = split-mode chain request). Late reports after `cancel` are ignored. |
| `GET` | `/internal/jobs/:id/config` | `{job, settings}` for the pipeline |
| `GET` | `/internal/google-token` | `{access_token}` — refresh token never leaves Cloudflare |

### Scheduler rules (cron + `/api/run-now` + terminal-callback continuation)

1. `enabled=1` (unless manual Run now) → fail stuck jobs (`running>7h`, `queued>6h`).
2. Any `queued|running` job → **skip** (never two runs).
3. `uploads_today ≥ 6` (UTC, derived from jobs with a YouTube URL) → **skip**.
4. An `upload_failed_quota` job exists → re-dispatch **it** (`stage=upload`) first.
5. Google connected + folder set → list videos **oldest first** → first file with
   **no job row** → insert job (unique `file_id` race-safe) → dispatch exactly one
   `recap.yml` run. Dispatch failure marks the job `failed` with the GitHub error.

---

## Secrets inventory

| Where | Name | Value / notes |
|---|---|---|
| Cloudflare (secret) | `ADMIN_PASSWORD` | dashboard password you choose |
| Cloudflare (secret) | `SESSION_SECRET` | `openssl rand -hex 32` |
| Cloudflare (secret) | `TOKEN_ENCRYPTION_KEY` | `openssl rand -base64 32` (must decode to 32 bytes) |
| Cloudflare (secret) | `PIPELINE_SECRET` | `openssl rand -hex 32` — **same value in GitHub** |
| Cloudflare (secret) | `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | OAuth web client |
| Cloudflare (secret) | `GH_ACTIONS_TOKEN` | fine-grained PAT, Actions R/W on the repo |
| Cloudflare (vars) | `GITHUB_OWNER/REPO/WORKFLOW`, `CRON_EXPR`, `SCHEDULE_DISPLAY` | wrangler.toml |
| GitHub (secret) | `PIPELINE_SECRET`, `GEMINI_API_KEY` | |
| GitHub (variable) | `WORKER_URL`, `LLM_PROVIDER`, `OLLAMA_URL`, `OLLAMA_MODEL` | |

Nothing else is ever embedded in code; `.dev.vars` holds **fake** values for
local dev only and is gitignored.

---

## Legal & platform safeguards

**Implemented in the product:**

- ⚠️ **Persistent dashboard warning** (every page): *only process content you
  own or have rights to — recaps of copyrighted films can receive Content ID
  claims or copyright strikes.*
- **AI-voice disclosure is mandatory and template-guaranteed**: every generated
  description ends with the disclosure line, and uploads set YouTube's
  `status.containsSyntheticMedia: true` (plus a `videos.update` follow-up since
  `insert` alone occasionally drops the flag). The thumbnail is also labeled
  “AI-NARRATED RECAP”.
- **Default privacy = private.** Unaudited YouTube API projects are restricted
  to private (Google has been relaxing the hard restriction, but private is the
  only safe default; the dashboard labels it “recommended”).
- **≤ 6 uploads/day**, enforced in the scheduler *and* on Approve/retry —
  never just in the pipeline.
- **One pipeline run at a time** (workflow `concurrency` group + D1 busy check),
  oldest-file-first queue, no auto-retry loops for failed files.

**To publish publicly (free):** request the YouTube API audit from the Google
Cloud console (YouTube API Services → your project → *Audit*), describing your
channel and use case. Approval removes the private-only restriction and raises
quota. Until then, flip videos to public manually in YouTube Studio if needed.

**Your responsibility:** AutoRecap processes whatever you point it at. Fair-use
outcomes vary by jurisdiction and content; when in doubt, use your own footage,
licensed stock, or public-domain films.

---

## Free-tier limits & troubleshooting

| Limit | Where | Handling |
|---|---|---|
| Gemini ~15 RPM / ~500 req/day (Flash-Lite) | free API | provider paces ≥4.5 s + backoff; a 2 h film ≈ 90 calls |
| YouTube ~6 uploads/day (practical) | scheduler | hard-enforced; `upload_failed_quota` retried next cron |
| YouTube 10,000 units/day | API | one upload = 1 unit; other calls negligible |
| Actions 6 h/run · 2,000 min/month (public) | GH | `timeout-minutes: 350`, split mode, single concurrency |
| Actions disk ≈ 14 GB | GH | staged deletions (see stage 9); pip + HF caches hit `actions/cache` |
| Workers 100 k req/day · cron 1,000/day | CF | one short tick/day + dashboard traffic |
| Drive storage | yours | source read-only; work bundle (KBs) + review video (your quota) |

**Common issues**

- *Job fails at `scenes`/`understand` with 429 after retries* → check
  aistudio.google.com/rate-limit for your project; another key in the **same**
  project shares quota (limits are per project, not per key).
- *“no refresh token returned”* on connect → revoke prior access at
  myaccount.google.com/permissions and reconnect (the flow already sends
  `prompt=consent`).
- *Uploads stuck private/failed audit* → expected pre-audit; see safeguards.
- *Chained dispatch failed* → check `GH_ACTIONS_TOKEN` scopes (Actions: RW).
- *Final length ±10 % error* → script word validation should prevent this;
  Retry regenerates the script.
- *Review upload 403 on an existing folder* → `drive.file` can only write into
  app-created/opened folders; clear the custom recap folder to let AutoRecap
  create `AutoRecaps` itself.

---

## Local development

```bash
# Worker API with local D1 + fake secrets
npx wrangler d1 migrations apply autorecap --local
npx wrangler dev                    # http://127.0.0.1:8787 (uses .dev.vars)

# simulate the daily cron while dev is running
curl "http://localhost:8787/cdn-cgi/handler/scheduled"

# dashboard proxy: point API_BASE_URL at http://127.0.0.1:8787 and serve
# dashboard/ with any static+functions host, or deploy both to staging.
```

- **Cloudflare Access instead of the password:** put your Pages domain behind
  Access (free ≤ 50 users) and keep the password login as a second factor or
  disable it by setting `ADMIN_PASSWORD` to a random string you store in
  1Password — both layers work independently.
- **Python pipeline:** `pip install -r pipeline/requirements.txt
  --extra-index-url https://download.pytorch.org/whl/cpu`, export
  `WORKER_URL PIPELINE_SECRET JOB_ID FILE_ID` (+ optional `STAGE`, `WORK_DIR`,
  `GEMINI_API_KEY`), then `python pipeline/pipeline.py`.
- **Swapping the LLM:** implement `pipeline/llm/base.py`'s `BaseProvider` and
  register it in `llm/get_provider()`; select it with the `LLM_PROVIDER` repo
  variable. Ollama is already wired up.
- **Swapping the TTS:** implement `tts.TTSBackend` and return it from
  `tts.get_backend()`; add your voices to `VOICE_LIST` (and `src/db.ts` so the
  dashboard lists them).

### Tests performed in this repo

- `wrangler deploy --dry-run` (bundles clean) + full `tsc` type-check of `src/`
- Worker integration suite against local D1: auth (401s, login, logout),
  settings validation, job lifecycle (running → review edit → completed →
  guards), quota counting, cancel + stale-report ignoring, stuck detection
  (7 h/6 h), busy rule, OAuth 302 + state cookie, chain-dispatch failure path
- Python: all modules import, SRT parser, script validator (±10 % + bounds),
  TF-IDF ranking, JSON extraction, chunking, config guards, workflow YAML parse,
  dashboard JS syntax check
# Optional Groq free-plan AI provider

The pipeline can use Groq's Qwen vision model for scene captions, clip review,
story analysis and script writing. In GitHub repository **Settings → Secrets and
variables → Actions**, create secret `GROQ_API_KEY` with your GroqCloud API key,
then set repository variable `LLM_PROVIDER` to `groq`. The key stays in Actions;
do not add it to the website, repository files, or dashboard settings.

Groq permits three images per request for this model; AutoRecap uses two to
leave room in the free plan's token budget, so it uses smaller
scene and clip-review batches when selected. The free plan has daily token and
request limits; a full film may exhaust them. On quota exhaustion the job stops
with a clear error and its completed analysis checkpoint can be resumed later.
The website's Gemini model selector applies only when `LLM_PROVIDER=gemini`.
