#!/usr/bin/env bash
# =============================================================================
# Mr4 Mart OS — ONE-COMMAND Turnkey Installer & Updater for sweetchilli
# Run:  chmod +x install_and_run.sh && ./install_and_run.sh
#
# What it does (idempotent — safe to re-run anytime for updates!):
#   1. Checks & installs OS deps (python3-venv, libheif1, curl, openssl, etc.)
#   2. Checks & installs Ollama (if missing), tunes for RTX 3070 8 GB, pulls glm-ocr + qwen2.5-coder:7b
#   3. Creates Python venv, installs requirements, generates .env (keeps existing!)
#   4. Builds React (Vite) PWA into server/static/ (if prebuilt files missing & npm exists)
#   5. Runs smoke_test.py (verifies DB, auth, math, checksums, PDF, backup, 7 OCR handlers)
#   6. Installs & enables systemd auto-start services:
#        - mr4-server.service      (auto-restarts on crash / reboot / power loss)
#        - mr4-net-watchdog.timer  (checks internet & tunnels every 2 minutes)
#        - mr4-backup.timer        (nightly safe SQLite backup at 03:30 AM)
#   7. Checks Tailscale / prints HTTPS command & verifies /api/health
# =============================================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_USER="${SUDO_USER:-$(whoami)}"
SERVER_DIR="$APP_DIR/server"
WEB_DIR="$APP_DIR/web"
MODEL="${OLLAMA_MODEL:-glm-ocr}"
JSON_MODEL="${OLLAMA_JSON_MODEL:-qwen2.5-coder:7b}"

echo "=========================================="
echo "  Mr4 Mart OS — Turnkey Server Installer"
echo "  Dir: $APP_DIR | User: $APP_USER"
echo "=========================================="

# 1. OS packages
echo "==> [1/7] Checking OS packages..."
if command -v apt-get >/dev/null 2>&1; then
  MISSING=()
  for pkg in python3 python3-venv python3-pip libheif1 curl openssl; do
    dpkg -s "$pkg" >/dev/null 2>&1 || MISSING+=("$pkg")
  done
  if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "Installing missing packages: ${MISSING[*]}"
    sudo apt-get update -y
    sudo apt-get install -y "${MISSING[@]}"
  else
    echo "All required OS packages already installed."
  fi
fi

# 2. Ollama check, RTX 3070 tuning & model pull
echo "==> [2/7] Checking Ollama & model ($MODEL)..."
if ! command -v ollama >/dev/null 2>&1; then
  echo "Ollama not found — installing..."
  curl -fsSL https://ollama.com/install.sh | sh
fi
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo cp "$SERVER_DIR/systemd/ollama-override.conf" /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload
sudo systemctl enable ollama
sudo systemctl restart ollama
sleep 2
if ! ollama list | awk '{print $1}' | grep -q "^${MODEL}"; then
  echo "Pulling $MODEL (dedicated OCR model — ~2.2 GB)..."
  ollama pull "$MODEL"
else
  echo "$MODEL already installed."
fi
if [ -n "$JSON_MODEL" ] && ! ollama list | awk '{print $1}' | grep -q "^${JSON_MODEL}"; then
  echo "Pulling $JSON_MODEL (JSON structuring model — ~4.7 GB)..."
  ollama pull "$JSON_MODEL"
else
  echo "$JSON_MODEL already installed."
fi

# 3. Python venv & .env
echo "==> [3/7] Setting up Python backend..."
cd "$SERVER_DIR"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q

if [ ! -f .env ]; then
  cp .env.example .env
  SECRET="$(openssl rand -hex 32)"
  SETUP_TOK="$(openssl rand -hex 16)"
  sed -i "s/^JWT_SECRET=.*/JWT_SECRET=${SECRET}/" .env
  sed -i "s/^SETUP_TOKEN=.*/SETUP_TOKEN=${SETUP_TOK}/" .env
  sed -i "s/^OLLAMA_MODEL=.*/OLLAMA_MODEL=${MODEL}/" .env
  sed -i "s/^OLLAMA_JSON_MODEL=.*/OLLAMA_JSON_MODEL=${JSON_MODEL}/" .env
  echo "Created .env with fresh random JWT_SECRET and SETUP_TOKEN."
  echo ">>> SAVE THIS ONE-TIME SETUP TOKEN (for creating the first Owner account): $SETUP_TOK"
else
  echo "Keeping existing .env."
  if grep -q 'CORS_ORIGINS=\["\*"\]' .env 2>/dev/null || grep -q '^JWT_EXPIRE_HOURS=168' .env 2>/dev/null; then
    echo "NOTICE: Existing .env has old defaults (CORS_ORIGINS=[\"*\"] or JWT_EXPIRE_HOURS=168)."
    echo "        Review .env against .env.example to tighten (never overwrites your JWT_SECRET)."
  fi
fi
chmod +x "$SERVER_DIR/scripts/"*.sh

# 4. Build PWA (always rebuild if web/ sources exist & npm is present; otherwise keep prebuilt static/)
echo "==> [4/7] Checking React PWA bundle..."
if command -v npm >/dev/null 2>&1 && [ -d "$WEB_DIR" ] && [ -f "$WEB_DIR/package.json" ]; then
  echo "Building latest React PWA into server/static/..."
  cd "$WEB_DIR"
  npm install --no-audit --no-fund
  npm run build
  cd "$SERVER_DIR"
elif [ -f "$SERVER_DIR/static/index.html" ]; then
  echo "Using prebuilt PWA bundle at server/static/."
else
  echo "NOTE: server/static/index.html missing and npm not found. API will still run."
fi

# 5. Run full smoke test
echo "==> [5/7] Running smoke tests..."
python scripts/smoke_test.py

# 6. Install systemd auto-start, root-owned 2-min watchdog & nightly backup
echo "==> [6/7] Installing systemd services (auto-restart, root-owned 2-min watchdog, nightly backup)..."
sudo install -m 0755 -o root -g root "$SERVER_DIR/scripts/net_watchdog.sh" /usr/local/bin/mr4-net-watchdog.sh

sed "s|/home/rhead/mr4-mart-os|$APP_DIR|g; s|User=rhead|User=$APP_USER|g" \
  "$SERVER_DIR/systemd/mr4-server.service" | sudo tee /etc/systemd/system/mr4-server.service >/dev/null

sudo cp "$SERVER_DIR/systemd/mr4-net-watchdog.service" /etc/systemd/system/mr4-net-watchdog.service
sudo cp "$SERVER_DIR/systemd/mr4-net-watchdog.timer" /etc/systemd/system/mr4-net-watchdog.timer

sed "s|__APP_DIR__|$APP_DIR|g; s|__APP_USER__|$APP_USER|g" \
  "$SERVER_DIR/systemd/mr4-backup.service" | sudo tee /etc/systemd/system/mr4-backup.service >/dev/null
sudo cp "$SERVER_DIR/systemd/mr4-backup.timer" /etc/systemd/system/mr4-backup.timer

sudo systemctl daemon-reload
sudo systemctl enable mr4-server.service
sudo systemctl restart mr4-server.service
sudo systemctl enable --now mr4-net-watchdog.timer
sudo systemctl enable --now mr4-backup.timer

# 7. Verify health
echo "==> [7/7] Verifying server health..."
sleep 2
curl -fsS http://127.0.0.1:8000/api/health || echo "WARNING: Health check not ready yet — check: journalctl -u mr4-server -n 40"
echo ""
echo "=========================================="
echo "  Mr4 Mart OS is LIVE on port 8000!"
echo "  Auto-restart on crash/reboot: ENABLED"
echo "  Internet watchdog (every 2m): ENABLED"
echo "  Nightly backup (03:30 AM):    ENABLED"
echo ""
echo "  Remote HTTPS access (zero router ports):"
echo "    Tailscale:  tailscale up && sudo tailscale serve --bg http://127.0.0.1:8000"
echo "    OR Cloudflare Tunnel: cloudflared tunnel ..."
echo "  Power-loss tip: enable 'Restore on AC Power Loss' in sweetchilli BIOS!"
echo "=========================================="
