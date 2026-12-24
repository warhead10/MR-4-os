from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import settings
from app.db import init_db
from app.events import bus
from app.ocr.handlers import register_default_handlers
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import HEIF_ENABLED
from app.ocr.queue import ocr_queue
from app.routers import auth, closeout, inventory, lottery, ocr, sync
from app.utils.dates import current_business_date

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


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

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

settings.ensure_dirs()
app.mount("/media", StaticFiles(directory=str(settings.resolved_media_dir)), name="media")

app.include_router(auth.router)
app.include_router(sync.router)
app.include_router(ocr.router)
app.include_router(lottery.router)
app.include_router(closeout.router)
app.include_router(inventory.router)


@app.get("/api/health", tags=["system"])
async def health() -> dict[str, object]:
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
        "db_path": str(settings.resolved_db_path),
        "ocr_pending": ocr_queue.pending_count,
        "connected_devices": bus.subscriber_count,
        "ollama": ollama,
    }


# Serve built React (Vite) PWA directly from sweetchilli (one HTTPS URL, zero CORS issues!)
if (STATIC_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str):
    if full_path.startswith(("api/", "media/")):
        return {"detail": "Not found"}
    candidate = STATIC_DIR / full_path
    if full_path and candidate.is_file():
        return FileResponse(str(candidate))
    index = STATIC_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return {"app": settings.app_name, "status": "api_running_pwa_not_built_yet"}
