from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.auth import get_current_user
from app.config import settings
from app.db import get_db, init_db
from app.events import bus
from app.ocr.handlers import register_default_handlers
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import HEIF_ENABLED
from app.ocr.queue import ocr_queue
from app.routers import auth, closeout, inventory, lottery, ocr, sync
from app.utils.dates import current_business_date

STATIC_DIR = (Path(__file__).resolve().parent.parent / "static").resolve()


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.ensure_dirs()
    init_db()
    register_default_handlers()
    bus.bind_loop(asyncio.get_running_loop())
    await ocr_queue.start()
    try:
        yield
    finally:
        await ocr_queue.stop()


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    lifespan=lifespan,
)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

settings.ensure_dirs()

# Public /media mount REMOVED for security — photos served strictly via /api/ocr/jobs/{id}/photo/{index}
app.include_router(auth.router)
app.include_router(sync.router)
app.include_router(ocr.router)
app.include_router(lottery.router)
app.include_router(closeout.router)
app.include_router(inventory.router)


@app.get("/api/health", tags=["system"])
async def public_health() -> dict[str, object]:
    """Minimal unauthenticated liveness check (for watchdog / load balancers)."""
    with get_db() as conn:
        initialized = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] > 0
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": __version__,
        "initialized": initialized,
    }


@app.get("/api/system/health", tags=["system"])
async def detailed_health(_: dict = Depends(get_current_user)) -> dict[str, object]:
    """Authenticated diagnostic status for Settings view (Ollama, GPU, HEIC, business date)."""
    ollama = await ollama_client.health()
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": __version__,
        "store": settings.store_name,
        "timezone": settings.timezone,
        "business_date": current_business_date(),
        "heif_enabled": HEIF_ENABLED,
        "pwa_ready": (STATIC_DIR / "index.html").exists(),
        "ocr_pending": ocr_queue.pending_count,
        "connected_devices": bus.subscriber_count,
        "ollama": ollama,
    }


if (STATIC_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str):
    # Return true HTTP 404 for unknown API or media routes
    if full_path.startswith(("api/", "media/")) or full_path in {"api", "media"}:
        raise HTTPException(status_code=404, detail="Not found")

    # Strictly guard against path traversal (e.g. /%2e%2e/.env, /%2e%2e/data/mr4_mart.db)
    if full_path:
        if "\x00" in full_path or "\\" in full_path:
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (STATIC_DIR / full_path).resolve()
        if not candidate.is_relative_to(STATIC_DIR):
            raise HTTPException(status_code=404, detail="Not found")
        if candidate.is_file():
            return FileResponse(str(candidate))

    index = STATIC_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return {"app": settings.app_name, "status": "api_running_pwa_not_built_yet"}
