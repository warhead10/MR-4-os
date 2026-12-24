"""Official Texas Lottery scratch-ticket game lookup + SQLite cache.

Solves the per-game pack_size problem (e.g. $3 games can be 75 OR 125 tickets/pack)
and automatically enriches Activated Pack Reports (GAME-PACK # -> Name, $ Value, Pack Size,
and Guaranteed Total Prize per Pack).
"""
from __future__ import annotations

import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

from app.config import settings
from app.db import get_db, utc_now_iso

_HEADERS = {
    "User-Agent": "Mr4MartOS/1.0 (Store Backoffice Game Lookup)",
    "Accept": "text/html,application/xhtml+xml",
}


def get_cached_game(game_no: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM lottery_games WHERE game_no = ?", (int(game_no),)).fetchone()
    return dict(row) if row else None


def save_game(
    *,
    game_no: int,
    name: str | None,
    value: int,
    pack_size: int,
    guaranteed_prize_per_pack: float | None = None,
    source_url: str | None = None,
    lookup_source: str = "manual",
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_db() as conn:
        conn.execute(
            """INSERT INTO lottery_games
               (game_no, name, value, pack_size, guaranteed_prize_per_pack, source_url, lookup_source, fetched_at, active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
               ON CONFLICT(game_no) DO UPDATE SET
                 name = COALESCE(excluded.name, lottery_games.name),
                 value = excluded.value,
                 pack_size = excluded.pack_size,
                 guaranteed_prize_per_pack = COALESCE(excluded.guaranteed_prize_per_pack, lottery_games.guaranteed_prize_per_pack),
                 source_url = COALESCE(excluded.source_url, lottery_games.source_url),
                 lookup_source = excluded.lookup_source,
                 fetched_at = excluded.fetched_at,
                 active = 1""",
            (
                int(game_no),
                name,
                int(value),
                int(pack_size),
                guaranteed_prize_per_pack,
                source_url,
                lookup_source,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM lottery_games WHERE game_no = ?", (int(game_no),)).fetchone()
    return dict(row)


def _parse_game_html(html: str, game_no: int) -> dict[str, Any] | None:
    soup = BeautifulSoup(html, "html.parser")
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

    # Game name usually appears inside h1/h2 or title
    name: str | None = None
    for tag in soup.select("h1, h2"):
        candidate = tag.get_text(" ", strip=True)
        if candidate and str(game_no) in candidate:
            name = re.sub(rf"\b{game_no}\b\s*[-–:]?\s*", "", candidate).strip() or candidate
            break
    if not name and soup.title:
        title_txt = soup.title.get_text(" ", strip=True)
        name = re.sub(r"Texas Lottery.*$", "", title_txt, flags=re.IGNORECASE).strip(" -|")

    # Ticket Price ($1-$100)
    price_match = re.search(r"Ticket Price[:\s]*\$?\s*(\d{1,3})", text, flags=re.IGNORECASE)
    if not price_match:
        return None
    value = int(price_match.group(1))

    # Pack Size (e.g. "Pack Size: 25 tickets" or "Tickets per Pack: 75" or "001 and end with 025")
    pack_match = re.search(r"(?:Pack Size|Tickets\s*(?:per|in)\s*Pack)[:\s]*(\d{2,3})", text, flags=re.IGNORECASE)
    if not pack_match:
        pack_match = re.search(r"end\s+with\s+0*(\d{2,3})", text, flags=re.IGNORECASE)
    if not pack_match:
        return None
    pack_size = int(pack_match.group(1))

    # Optional guaranteed prize total per pack
    guar_match = re.search(
        r"Guaranteed\s+(?:Total\s+)?Prize[^$]{0,30}\$\s*([\d,]+(?:\.\d{1,2})?)",
        text,
        flags=re.IGNORECASE,
    )
    guaranteed: float | None = float(guar_match.group(1).replace(",", "")) if guar_match else None

    return {
        "game_no": int(game_no),
        "name": name or f"Game #{game_no}",
        "value": value,
        "pack_size": pack_size,
        "guaranteed_prize_per_pack": guaranteed,
    }


async def lookup_tx_lottery_game(game_no: int, *, force_refresh: bool = False) -> dict[str, Any] | None:
    """Return cached game if present; otherwise fetch official texaslottery.com page."""
    if not force_refresh:
        cached = get_cached_game(game_no)
        if cached:
            return cached

    if not settings.tx_lottery_lookup_enabled:
        return None

    base = settings.tx_lottery_base_url.rstrip("/")
    candidate_urls = [
        f"{base}/export/sites/lottery/Games/Scratch_Offs/details.html_{game_no}.html",
        f"{base}/export/sites/lottery/Games/Scratch_Offs/all.html",
    ]

    async with httpx.AsyncClient(timeout=15.0, headers=_HEADERS, follow_redirects=True) as client:
        for url in candidate_urls:
            try:
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                if f"{game_no}" in url:
                    parsed = _parse_game_html(resp.text, game_no)
                    if parsed:
                        return save_game(**parsed, source_url=str(resp.url), lookup_source="texaslottery.com")
                else:
                    # Try finding a link to this game's detail page from the index
                    soup = BeautifulSoup(resp.text, "html.parser")
                    link = soup.find("a", href=re.compile(rf"details\.html_{game_no}\.html|game={game_no}\b"))
                    if link and link.get("href"):
                        href = str(link["href"])
                        detail_url = href if href.startswith("http") else f"{base}/{href.lstrip('/')}"
                        d_resp = await client.get(detail_url)
                        if d_resp.status_code == 200:
                            parsed = _parse_game_html(d_resp.text, game_no)
                            if parsed:
                                return save_game(**parsed, source_url=str(d_resp.url), lookup_source="texaslottery.com")
            except Exception:
                continue

    return None
