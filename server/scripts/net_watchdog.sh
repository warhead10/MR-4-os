#!/usr/bin/env bash
# Internet & service watchdog — runs every 2 minutes via systemd timer.
# Checks: (1) local FastAPI health, (2) outbound internet, (3) Tailscale/Cloudflared tunnel.
set -euo pipefail

LOG_TAG="mr4-watchdog"

# 1. Keep local FastAPI alive
if ! curl -fsS --max-time 5 http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
  logger -t "$LOG_TAG" "mr4-server unhealthy — restarting..."
  systemctl restart mr4-server || true
fi

# 2. Check outbound internet reachability (lightweight, no spam)
if curl -fsS --max-time 6 https://1.1.1.1/cdn-cgi/trace >/dev/null 2>&1 \
   || curl -fsS --max-time 6 https://www.google.com/generate_204 >/dev/null 2>&1; then
  # Internet is UP — make sure tunnel services are healthy if installed
  if systemctl is-enabled --quiet tailscaled 2>/dev/null; then
    if ! tailscale status >/dev/null 2>&1; then
      logger -t "$LOG_TAG" "Tailscale disconnected while internet is up — restarting tailscaled..."
      systemctl restart tailscaled || true
    fi
  fi
  if systemctl is-enabled --quiet cloudflared 2>/dev/null; then
    if ! systemctl is-active --quiet cloudflared 2>/dev/null; then
      logger -t "$LOG_TAG" "cloudflared inactive while internet is up — restarting cloudflared..."
      systemctl restart cloudflared || true
    fi
  fi
else
  logger -t "$LOG_TAG" "Internet outage detected — will retry in 2 minutes."
fi
