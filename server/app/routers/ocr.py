from __future__ import annotations

import json
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image

from app.auth import get_current_user
from app.config import settings
from app.db import get_db, utc_now_iso
from app.ocr.handlers import PLANNED_DOC_TYPES, list_supported_doc_types
from app.ocr.preprocess import HEIF_ENABLED  # ensures pillow_heif opener is registered if installed
from app.ocr.queue import ocr_queue
from app.services.audit import get_idempotent_response, store_idempotent_response
from app.utils.dates import current_business_date, validate_business_date

router = APIRouter(prefix="/api/ocr", tags=["ocr"])

_ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
_ALLOWED_DOC_TYPES = set(PLANNED_DOC_TYPES.keys())
_CHUNK_BYTES = 64 * 1024


def _is_inside_media(p: str) -> bool:
    try:
        Path(p).resolve().relative_to(settings.resolved_media_dir.resolve())
        return True
    except ValueError:
        return False


def _job_row_to_dict(row) -> dict:
    d = dict(row)
    paths = json.loads(d.pop("photo_paths_json") or "[]")
    d["photo_count"] = len(paths)
    d["parsed"] = json.loads(d.pop("parsed_json")) if d.get("parsed_json") else None
    d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
    d["checksum_ok"] = None if d.get("checksum_ok") is None else bool(d["checksum_ok"])
    d["media_urls"] = [f"/api/ocr/jobs/{d['id']}/photo/{i}" for i in range(len(paths))]
    return d


def _cleanup_paths(paths: list[str]) -> None:
    for p in paths:
        try:
            Path(p).unlink(missing_ok=True)
        except Exception:
            pass


def _verify_real_image(dest: Path) -> None:
    """Confirm uploaded bytes are a valid, decodable image (blocks spoofed/corrupt uploads)."""
    try:
        with Image.open(dest) as img:
            img.verify()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Uploaded file is not a valid image ({dest.suffix}): {exc}",
        ) from exc


@router.get("/doc-types")
def get_doc_types(_: dict = Depends(get_current_user)) -> list[dict]:
    return list_supported_doc_types()


@router.post("/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_for_ocr(
    doc_type: str = Form(...),
    business_date: str | None = Form(None),
    files: list[UploadFile] = File(...),
    user: dict = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Upload 1–5 real image files with streaming size limits, image verification & idempotency."""
    clean_type = doc_type.strip()
    if clean_type not in _ALLOWED_DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"Unknown doc_type '{doc_type}'.")

    raw_date = (business_date or current_business_date()).strip()
    try:
        bdate = validate_business_date(raw_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Check idempotency before saving any bytes to disk
    with get_db() as conn:
        cached = get_idempotent_response(conn, idempotency_key, f"ocr_upload:{bdate}:{clean_type}")
        if cached:
            code, payload = cached
            return JSONResponse(status_code=code, content=payload)
        daily_count = conn.execute(
            "SELECT COUNT(*) AS c FROM ocr_jobs WHERE business_date = ?", (bdate,)
        ).fetchone()["c"]
        if int(daily_count) >= settings.max_daily_uploads:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Daily upload limit ({settings.max_daily_uploads}) reached for {bdate}.",
            )

    if not files:
        raise HTTPException(status_code=400, detail="At least one photo is required")
    if len(files) > settings.max_files_per_upload:
        raise HTTPException(
            status_code=400,
            detail=f"Too many files ({len(files)}). Maximum {settings.max_files_per_upload} per upload.",
        )

    media_root = settings.resolved_media_dir.resolve()
    day_dir = (media_root / bdate / clean_type).resolve()
    if not day_dir.is_relative_to(media_root):
        raise HTTPException(status_code=400, detail="Invalid upload path")
    day_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: list[str] = []
    try:
        for f in files:
            suffix = Path(f.filename or "photo.jpg").suffix.lower() or ".jpg"
            if suffix not in _ALLOWED_SUFFIXES:
                raise HTTPException(status_code=400, detail=f"Unsupported file type: {suffix}")
            dest = (day_dir / f"{secrets.token_hex(8)}{suffix}").resolve()
            if not dest.is_relative_to(media_root):
                raise HTTPException(status_code=400, detail="Invalid destination path")

            total_bytes = 0
            with dest.open("wb") as out:
                while True:
                    chunk = await f.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > settings.max_upload_bytes:
                        out.close()
                        dest.unlink(missing_ok=True)
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"Image exceeds max size of {settings.max_upload_bytes // (1024 * 1024)} MB.",
                        )
                    out.write(chunk)

            if total_bytes == 0:
                dest.unlink(missing_ok=True)
                continue

            saved_paths.append(str(dest))
            _verify_real_image(dest)

        if not saved_paths:
            raise HTTPException(status_code=400, detail="Uploaded files were empty")
    except Exception:
        _cleanup_paths(saved_paths)
        raise

    now = utc_now_iso()
    payload: dict[str, object] = {
        "doc_type": clean_type,
        "business_date": bdate,
        "status": "queued",
        "photo_count": len(saved_paths),
        "heif_enabled": HEIF_ENABLED,
    }
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO ocr_jobs(doc_type, business_date, photo_paths_json, status, created_by, created_at)
               VALUES (?, ?, ?, 'queued', ?, ?)""",
            (clean_type, bdate, json.dumps(saved_paths), user["id"], now),
        )
        job_id = int(cur.lastrowid)
        payload["job_id"] = job_id
        store_idempotent_response(conn, idempotency_key, f"ocr_upload:{bdate}:{clean_type}", user["id"], 202, payload)

    ocr_queue.enqueue(job_id)
    return payload


@router.get("/jobs")
def list_jobs(
    business_date: str | None = Query(None),
    doc_type: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    _: dict = Depends(get_current_user),
) -> list[dict]:
    clauses: list[str] = []
    params: list[object] = []
    if business_date:
        try:
            clauses.append("business_date = ?")
            params.append(validate_business_date(business_date))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if doc_type:
        if doc_type not in _ALLOWED_DOC_TYPES:
            raise HTTPException(status_code=400, detail=f"Unknown doc_type '{doc_type}'.")
        clauses.append("doc_type = ?")
        params.append(doc_type)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM ocr_jobs {where} ORDER BY created_at DESC LIMIT ?",
            params,
        ).fetchall()
    return [_job_row_to_dict(r) for r in rows]


@router.get("/jobs/{job_id}")
def get_job(job_id: int, _: dict = Depends(get_current_user)) -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM ocr_jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="OCR job not found")
    return _job_row_to_dict(row)


@router.get("/jobs/{job_id}/photo/{index}")
def get_job_photo(job_id: int, index: int, _: dict = Depends(get_current_user)) -> FileResponse:
    """Auth-gated original receipt photo viewer."""
    with get_db() as conn:
        row = conn.execute("SELECT photo_paths_json FROM ocr_jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="OCR job not found")
    paths = json.loads(row["photo_paths_json"] or "[]")
    if index < 0 or index >= len(paths):
        raise HTTPException(status_code=404, detail="Photo index not found")
    target = Path(paths[index]).resolve()
    if not _is_inside_media(str(target)) or not target.is_file():
        raise HTTPException(status_code=404, detail="Photo file not found")
    return FileResponse(str(target))
