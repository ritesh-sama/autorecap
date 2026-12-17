#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# AutoRecap — one-shot deploy to Cloudflare
#
#   ./deploy.sh
#
# Does everything Cloudflare-side automatically:
#   1. creates the D1 database (if not yet created) and applies migrations
#   2. asks for your GitHub repo coordinates and patches wrangler.toml
#   3. generates/collects Worker secrets (ADMIN_PASSWORD, SESSION_SECRET,
#      TOKEN_ENCRYPTION_KEY, PIPELINE_SECRET, Google OAuth, GitHub PAT)
#   4. deploys the API + scheduler Worker  (cron + D1 + routes)
#   5. creates + deploys the Pages dashboard and wires it to the Worker
#   6. prints the exact remaining checklist (Google redirect URI, GitHub
#      repo secrets/vars, push instructions)
#
# Prerequisite: Node.js 18+ (wrangler runs through npx — nothing to install).
# The first command opens a browser for Cloudflare login.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "$0")"

W="npx --yes wrangler@4"
B=$'\033[1m'; R=$'\033[0m'
step() { printf '\n%s== %s ==%s\n' "$B" "$*" "$R"; }
info() { printf '  %s\n' "$*"; }
die()  { printf '\n\033[31mERROR: %s\033[0m\n' "$*"; exit 1; }

command -v node >/dev/null 2>&1 || die "Node.js 18+ is required — https://nodejs.org"
NODE_MAJOR=$(node -p 'process.versions.node.split(".")[0]')
[ "$NODE_MAJOR" -ge 18 ] || die "Node.js 18+ required (found $(node -v))"

ask() { # ask VAR "prompt" ["default"]
  local var=$1 prompt=$2 def=${3:-} val=""
  if [ -t 0 ]; then read -rp "$prompt${def:+ [$def]}: " val || true; fi
  val="${val:-$def}"
  printf -v "$var" '%s' "$val"
}
rand() { # rand BYTES → hex
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex "$1"
  else node -e "console.log(require('crypto').randomBytes($1).toString('hex'))"; fi
}
rand_b64() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -base64 32 | tr -d '\n'
  else node -e "console.log(require('crypto').randomBytes(32).toString('base64'))"; fi
}
repl() { # repl FILE OLD NEW (portable in-place replace via node)
  node -e '
    const fs = require("fs");
    const [f, o, n] = process.argv.slice(1);
    const s = fs.readFileSync(f, "utf8");
    if (!s.includes(o)) process.exit(0);
    fs.writeFileSync(f, s.split(o).join(n));
  ' "$1" "$2" "$3"
}
put_secret() { # put_secret NAME VALUE
  local name=$1 val=${2:-}
  if [ -z "$val" ]; then
    info "(skipping $name — set later with: npx wrangler secret put $name)"
    return 0
  fi
  if printf '%s' "$val" | $W secret put "$name" >/dev/null 2>&1; then
    info "secret set: $name"
  else
    die "failed to set secret $name (are you logged in to Cloudflare?)"
  fi
}

printf '%s\n' "┌──────────────────────────────────────────────────────────────┐"
printf '%s\n' "│  🎬 AutoRecap — Cloudflare deploy                           │"
printf '%s\n' "└──────────────────────────────────────────────────────────────┘"
info "Wrangler will open a browser for Cloudflare login on the first command."

# ── 1. GitHub coordinates (patched into wrangler.toml [vars]) ────────────────
step "GitHub repository"
ask GHO "GitHub owner (your username)" "YOUR_GITHUB_USER"
ask GHR "GitHub repo name" "autorecap"
repl wrangler.toml 'GITHUB_OWNER = "YOUR_GITHUB_USER"' "GITHUB_OWNER = \"$GHO\""
repl wrangler.toml 'GITHUB_REPO = "autorecap"' "GITHUB_REPO = \"$GHR\""
[ "$GHO" = "YOUR_GITHUB_USER" ] && info "⚠ remember to set a real GitHub owner or dispatches will 404"

# ── 2. D1 database + migrations ──────────────────────────────────────────────
step "D1 database"
DB_ID=""
if grep -q "REPLACE_WITH_DATABASE_ID" wrangler.toml; then
  info "creating database 'autorecap'…"
  CREATE_OUT=$($W d1 create autorecap 2>&1 || true)
  DB_ID=$(printf '%s' "$CREATE_OUT" | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -n1 || true)
  if [ -z "$DB_ID" ]; then
    printf '%s\n' "$CREATE_OUT"
    ask DB_ID "Paste the database_id (shown above or from: npx wrangler d1 list)"
  fi
  [ -n "$DB_ID" ] || die "no database_id — run 'npx wrangler d1 create autorecap' and retry"
  repl wrangler.toml "REPLACE_WITH_DATABASE_ID" "$DB_ID"
  info "database_id = $DB_ID"
else
  info "database_id already configured"
fi
$W d1 migrations apply autorecap --remote
info "migrations applied"

# ── 3. Secrets ───────────────────────────────────────────────────────────────
step "Worker secrets"
ask ADMIN_PASSWORD "Dashboard admin password (empty = random)" ""
if [ -z "$ADMIN_PASSWORD" ]; then ADMIN_PASSWORD=$(rand 12); info "generated admin password: $ADMIN_PASSWORD"; fi
put_secret ADMIN_PASSWORD "$ADMIN_PASSWORD"

SESSION_SECRET=$(rand 32)
put_secret SESSION_SECRET "$SESSION_SECRET"

TOKEN_ENCRYPTION_KEY=$(rand_b64)
put_secret TOKEN_ENCRYPTION_KEY "$TOKEN_ENCRYPTION_KEY"

PIPELINE_SECRET=$(rand 32)
put_secret PIPELINE_SECRET "$PIPELINE_SECRET"

ask GOOGLE_CLIENT_ID "Google OAuth Client ID (empty = set later)" ""
put_secret GOOGLE_CLIENT_ID "$GOOGLE_CLIENT_ID"
ask GOOGLE_CLIENT_SECRET "Google OAuth Client Secret (empty = set later)" ""
put_secret GOOGLE_CLIENT_SECRET "$GOOGLE_CLIENT_SECRET"
ask GH_ACTIONS_TOKEN "GitHub PAT with Actions R/W on the repo (empty = set later)" ""
put_secret GH_ACTIONS_TOKEN "$GH_ACTIONS_TOKEN"

# ── 4. API + scheduler Worker ────────────────────────────────────────────────
step "Deploying API Worker (routes + D1 + cron)"
DEPLOY_OUT=$($W deploy 2>&1) || { printf '%s\n' "$DEPLOY_OUT"; die "worker deploy failed"; }
printf '%s\n' "$DEPLOY_OUT" | tail -n 6
WORKER_URL=$(printf '%s' "$DEPLOY_OUT" | grep -oE 'https://[a-zA-Z0-9.-]+\.workers\.dev' | head -n1 || true)
if [ -z "$WORKER_URL" ]; then
  ask WORKER_URL "Worker URL not detected — paste it (e.g. https://autorecap-api.you.workers.dev)"
fi
[ -n "$WORKER_URL" ] || die "no Worker URL"
info "API: $WORKER_URL"

# ── 5. Pages dashboard ───────────────────────────────────────────────────────
step "Deploying Pages dashboard"
repl dashboard/wrangler.toml 'API_BASE_URL = "https://autorecap-api.YOUR_SUBDOMAIN.workers.dev"' \
         "API_BASE_URL = \"$WORKER_URL\""
(
  cd dashboard
  $W pages project create autorecap-dashboard >/dev/null 2>&1 || true   # ok if it exists
  PAGES_OUT=$($W pages deploy 2>&1) || { printf '%s\n' "$PAGES_OUT"; die "pages deploy failed"; }
  printf '%s\n' "$PAGES_OUT" | tail -n 5
  PAGES_URL=$(printf '%s' "$PAGES_OUT" | grep -oE 'https://[a-zA-Z0-9.-]+\.pages\.dev' | head -n1 || true)
  printf '%s' "${PAGES_URL:-}" > /tmp/autorecap_pages_url
)
PAGES_URL=$(cat /tmp/autorecap_pages_url 2>/dev/null || true)
if [ -z "$PAGES_URL" ]; then
  ask PAGES_URL "Pages URL not detected — paste it (e.g. https://autorecap-dashboard.pages.dev)"
fi
info "Dashboard: $PAGES_URL"

# ── 6. Checklist ─────────────────────────────────────────────────────────────
step "✅ Deployed! Remaining one-time setup (all in your browser)"

cat <<EOF

  A. Google Cloud console  (console.cloud.google.com)
     • enable: Google Drive API, YouTube Data API v3
     • OAuth consent screen → add your account as test user
     • Credentials → OAuth client ID (Web application), redirect URI:
         ${PAGES_URL}/api/google/callback
     • paste Client ID/Secret:  npx wrangler secret put GOOGLE_CLIENT_ID
                                npx wrangler secret put GOOGLE_CLIENT_SECRET

  B. GitHub repo  (push this project to ${GHO}/${GHR}, branch main)
     • Settings → Secrets:   PIPELINE_SECRET  = ${PIPELINE_SECRET}
                             GEMINI_API_KEY   = <from aistudio.google.com/apikey>
     • Settings → Variables: WORKER_URL       = ${WORKER_URL}
     • (if you skipped it)   GH_ACTIONS_TOKEN = fine-grained PAT, Actions R/W
       ⚠ keep PIPELINE_SECRET private — shown here only so you can paste it.

  C. Open the dashboard → ${PAGES_URL}
     • sign in with the admin password above
     • Connect Google → paste your Drive folder → Run now 🎬

  Schedule: daily at 02:00 UTC — change it in wrangler.toml
  ([triggers] crons + SCHEDULE_DISPLAY), then re-run ./deploy.sh or
  'npx wrangler deploy'. Full docs: README.md
EOF
