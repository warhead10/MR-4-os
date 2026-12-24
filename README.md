# Mr4 Mart OS

Modular, multi-device, photo-first OCR + Closeout + Inventory & Order Recommendation system for **Mr 4 Food Mart** (Texas Lottery Retailer #152349, Store #AB123).

> Your existing deployed app in `../mr4-foodmart/` is untouched while we build `mr4-mart-os/`.

## Phase 1 (Built) — Server Foundation (`server/`)

- **FastAPI + SQLite (WAL mode)** — full future-ready schema covering Features 1, 2, 3, and 5 so upcoming features plug in without rewrites.
- **Auth & Roles** — PBKDF2-SHA256 + JWT login with `owner` / `staff` guards.
- **Real-Time Multi-Device Sync** — SSE event bus (`/api/sync/stream` + `/api/sync/state`).
- **Async Single-Worker OCR Queue** — tuned for `sweetchilli`'s **RTX 3070 (8 GB VRAM)** + Ollama (`qwen3-vl:8b`).
- **Image Preprocessing** — `.HEIC` support (`pillow-heif`), EXIF auto-rotation, yellow Texas Lottery watermark stripping, and 2-column sheet splitting (`1–40` | `41–80`).
- **Plugin OCR Handler Registry** (`app/ocr/handlers/`) — every new document type drops in as one small handler file.
- **Official Texas Lottery Game Lookup** (`app/services/tx_lottery_lookup.py`) — caches `game_no -> name, value, pack_size, guaranteed_prize_per_pack` (solves `$3` games having `75` vs `125` tickets/pack).
- **Exact Closeout & Checksum Math** (`app/utils/calc.py`) — locked formulas with `Non-Taxable` department-only protection against `$3,402` double-counting and full Texas Lottery credit payouts.
- **Seeded Data** — Lottery slots `1–80` + recurring vendors (`Andrews`, `Ben E. Keith`, `Dr Pepper`, `Pepsi`, `Coca-Cola`, `Everfresh`).
- **Online SQLite Backups** — safe while running (`scripts/backup.sh`).

## One-Command Turnkey Install on `sweetchilli`

```bash
# Copy the whole mr4-mart-os folder to sweetchilli (e.g. ~/mr4-mart-os)
cd ~/mr4-mart-os
chmod +x install_and_run.sh
./install_and_run.sh
```

`install_and_run.sh` automatically checks & installs OS dependencies (`libheif1`, `python3-venv`, `curl`, `openssl`), checks/installs Ollama, applies RTX 3070 8 GB tuning, pulls `qwen3-vl:8b`, builds `.env`, verifies the prebuilt PWA (`server/static/`), runs `smoke_test.py`, and enables:
- **`mr4-server.service`** — auto-starts on reboot/power loss & auto-restarts on crash
- **`mr4-net-watchdog.timer`** — checks internet & tunnels **every 2 minutes** and reconnects automatically
- **`mr4-backup.timer`** — nightly crash-safe SQLite backup at **03:30 AM CT**

### Remote Phone Access (HTTPS for PWA)
Install **Tailscale** on `sweetchilli` and on each phone/tablet, then enable HTTPS MagicDNS (`tailscale serve`) — no router port forwarding needed and zero mixed-content blocks.
