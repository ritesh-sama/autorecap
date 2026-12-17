# Deploy AutoRecap from your browser — no terminal, nothing installed

> **Why your upload failed:** dragging the project's files into Cloudflare's
> **Pages → Create → Upload** uses Pages' *direct-upload* path. It only accepts
> static website assets, rejects anything it doesn't recognise (that's the
> `wrangler.toml` → *"1 are unknown"* error), and it fundamentally **cannot**
> build a Worker, a cron trigger, a D1 database, or dashboard Functions — this
> project needs all four. The path below does everything through web pages:
> GitHub (code) + Cloudflare Workers Builds (deploy on push). ~30–40 minutes,
> zero commands, zero installs.

**You need two free accounts:** GitHub and Cloudflare.

---

## A · Put the code on GitHub (browser only)

GitHub's own drag-and-drop uploader refuses hidden folders — it would silently
drop `.github/workflows/recap.yml`, which is the engine of the whole system.
Use the small uploader page bundled in the zip instead; it reads
`autorecap.zip` in your browser and creates the repository through GitHub's
API.

1. Open **`tools/github-upload.html`** — double-click it inside `autorecap.zip`
   (or inside the extracted `autorecap` folder). It opens in your browser.
2. Create a token: github.com → **Settings → Developer settings → Personal
   access tokens → Tokens (classic) → Generate new token (classic)** → give it
   the **`repo`** scope → Generate → copy it.
3. On the uploader page: paste the token, keep repo name **`autorecap`**,
   leave **Public** selected (public repos get free, unlimited GitHub Actions
   minutes), click the zip chooser and select **`autorecap.zip`**, then press
   **Create repository & upload all files**.
4. Wait for the green **✓ Done!** and the link — your code is now on GitHub.
   (The token is only sent to `api.github.com` and is never stored.)

## B · Create the D1 database (Cloudflare dashboard)

5. dash.cloudflare.com → **Workers & Pages → D1 → Create database** → name it
   **`autorecap`** → Create. Open it and copy the **Database UUID**.
6. In your GitHub repo, open **`wrangler.toml` → ✎ pencil (edit)**:
   - replace `database_id = "REPLACE_WITH_DATABASE_ID"` with the UUID from
     step 5,
   - set `GITHUB_OWNER = "your-github-username"` (keep
     `GITHUB_REPO = "autorecap"`),
   - commit directly to `main`.

## C · Connect the repo — one build deploys everything

7. Cloudflare dashboard → **Workers & Pages → Create application → GitHub** →
   authorize and select your `autorecap` repo, then set:
   - **Root directory:** `/`
   - **Build command:** *(leave empty)*
   - **Install command:** *(leave empty)*
   - **Deploy command** (single line):

     ```bash
     npx --yes wrangler@4 d1 migrations apply autorecap --remote && npx --yes wrangler@4 deploy && (cd dashboard && (npx --yes wrangler@4 pages project create autorecap-dashboard --production-branch main || true) && npx --yes wrangler@4 pages deploy --branch main)
     ```

   - **Save and Deploy.** *If the creation form has no "Deploy command" field,
     finish creating, open the project → **Settings → Builds**, paste the
     command there, and press **Deploy**.*

   What that one command does: applies the D1 migrations → deploys the
   API/scheduler Worker → creates the dashboard Pages project (once) and
   deploys it. From now on **every push to `main` redeploys both**.

8. Wait for the first build to go green (**Builds** tab), then copy the
   **Worker URL** — `https://autorecap-api.<your-subdomain>.workers.dev` —
   from the build log or the Worker's **Settings → Domains & Routes**.

## D · Secrets and GitHub Actions wiring (all web forms)

9. Cloudflare → Worker **`autorecap-api` → Settings → Variables and
   Secrets** → add each as type **Secret** (encrypted):

   | name | value |
   |---|---|
   | `ADMIN_PASSWORD` | make up the dashboard login password |
   | `SESSION_SECRET` | long random string |
   | `TOKEN_ENCRYPTION_KEY` | long random string (32+ characters) |
   | `PIPELINE_SECRET` | long random string (copy it — needed below) |

   (Use any password manager's generator. These secrets are **kept** by future
   `wrangler deploy`s — the deploy only replaces secrets it is explicitly told
   about.)

10. GitHub repo → **Settings → Secrets and variables → Actions**:
    - **Secret** `PIPELINE_SECRET` — the *same value* as in Cloudflare,
    - **Secret** `GEMINI_API_KEY` — create at
      [aistudio.google.com](https://aistudio.google.com) → **Get API key**
      (free tier),
    - **Variable** (the *Variables* tab, not Secrets) `WORKER_URL` — the Worker
      URL from step 8.

11. GitHub → **`dashboard/wrangler.toml` → ✎** → set
    `API_BASE_URL = "https://autorecap-api.…workers.dev"` (the Worker URL) →
    commit to `main`. The push automatically redeploys and points the dashboard
    at the API.

## E · Google Cloud (OAuth + API keys) — also browser only

12. [console.cloud.google.com](https://console.cloud.google.com) → create a
    project → **APIs & Services → Library** → enable **YouTube Data API v3**
    and **Google Drive API**.
13. **APIs & Services → OAuth consent screen** → type **External** → fill the
    app name/email → **Save and continue** → **Audience**: add *your own Google
    account* under **Test users** → **Data access**: add the scopes
    `auth/drive.readonly`, `auth/drive.file`, `auth/youtube.upload` → save.
14. **Credentials → Create credentials → OAuth client ID** → type **Web
    application** → **Authorized redirect URIs** → add exactly:

    ```
    https://<your-pages-url>/api/google/callback
    ```

    where the Pages URL is shown at Cloudflare → **Workers & Pages →
    autorecap-dashboard** (usually `https://autorecap-dashboard.pages.dev`).
    Create → copy the **Client ID** and **Client secret**.
15. Cloudflare → Worker → **Settings → Variables and Secrets** → two more
    secrets: `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.

## F · First run

16. Open your dashboard (`https://<your-pages-url>`) → log in with
    `ADMIN_PASSWORD` → **Connect Google** (you'll see Google's
    "unverified app" warning — that's expected for your private app:
    **Advanced → continue**) → allow access → create or pick a folder in
    Drive → paste its link into **Settings → Drive folder** → set recap
    percentage / voice / language / privacy (defaults to **private**) →
    **Save**.
17. Press **Run now** (or wait for the 02:00 UTC cron) and watch the **Jobs**
    table — each of the 12 stages reports live. Add a `.mp4`/`.mkv` to the
    linked Drive folder and it gets queued automatically.

---

## Troubleshooting

| symptom | fix |
|---|---|
| Build fails on `d1 migrations` / "could not determine database_id" | the UUID wasn't pasted into `wrangler.toml` (step B6) — edit, commit, then **Retry** the build |
| Dashboard loads, login returns 501/502 | `API_BASE_URL` missing/wrong. Fallback: Cloudflare → Workers & Pages → **autorecap-dashboard → Settings → Environment variables → Secrets** → add `API_BASE_URL` = Worker URL, then push any commit (or **Retry deployment**) to restart it |
| Pipeline fails immediately with 403 | `PIPELINE_SECRET` differs between GitHub secret and Cloudflare secret — make them identical (step D9/D10) |
| Cron never fires | `wrangler.toml` `[triggers] crons` — edit it **and** the matching `SCHEDULE_DISPLAY` var together, commit |
| Changed something in Cloudflare UI that a deploy wiped | only *variables* defined in `wrangler.toml` are wrangler-managed; **secrets** set in the dashboard are preserved on every deploy |

Deployment is idempotent: re-running a failed build or pushing any commit to
`main` re-applies everything safely. The free tier covers it all — Workers
Builds gives 3,000 build-minutes/month (this build takes ~1–2).
