#!/usr/bin/env bash
# One-shot bootstrap script for sweetchilli (Linux + RTX 3070 8 GB + Ollama)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="$(dirname "$SCRIPT_DIR")"
cd "$SERVER_DIR"

echo "==> 1. Creating Python virtualenv & installing dependencies..."
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "==> 2. Preparing .env file..."
if [ ! -f .env ]; then
  cp .env.example .env
  SECRET="$(openssl rand -hex 32)"
  sed -i "s/^JWT_SECRET=.*/JWT_SECRET=${SECRET}/" .env
  echo "Generated fresh JWT_SECRET in .env"
else
  echo ".env already exists — keeping it."
fi

echo "==> 3. Running smoke test (DB, auth, formulas, checksums)..."
python scripts/smoke_test.py

echo "==> 4. Optional Ollama RTX 3070 8GB tuning commands:"
echo "    sudo mkdir -p /etc/systemd/system/ollama.service.d"
echo "    sudo cp systemd/ollama-override.conf /etc/systemd/system/ollama.service.d/override.conf"
echo "    sudo systemctl daemon-reload && sudo systemctl restart ollama"
echo "    ollama pull qwen3-vl:8b"
echo ""
echo "==> 5. Start server manually for testing:"
echo "    source .venv/bin/activate && uvicorn app.main:app --host 0.0.0.0 --port 8000"
echo "    Health check: curl http://127.0.0.1:8000/api/health"
echo ""
echo "==> 6. For 24/7 systemd service:"
echo "    sudo cp systemd/mr4-server.service /etc/systemd/system/"
echo "    sudo systemctl daemon-reload && sudo systemctl enable --now mr4-server"
