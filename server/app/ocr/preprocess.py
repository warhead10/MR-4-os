from __future__ import annotations

import base64
import io
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_ENABLED = True
except Exception:
    HEIF_ENABLED = False


def load_image(path: str | Path) -> Image.Image:
    """Load JPG/PNG/HEIC and apply EXIF orientation so rotated phone photos stand upright."""
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    return img.convert("RGB")


def resize_max(img: Image.Image, max_side: int = 1280) -> Image.Image:
    w, h = img.size
    longest = max(w, h)
    if longest <= max_side:
        return img
    scale = max_side / float(longest)
    return img.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)


def strip_yellow_watermark(img: Image.Image) -> Image.Image:
    """Suppress yellow/amber background watermarks on Texas Lottery thermal receipts.

    Yellow ink has high Red & Green and low Blue, whereas black thermal text is low across
    all channels. Using the Red channel with gentle contrast stretch keeps black text razor
    sharp while nearly erasing the yellow background logo.
    """
    arr = np.asarray(img, dtype=np.float32)
    red = arr[:, :, 0]
    p_low, p_high = np.percentile(red, [2, 92])
    if p_high - p_low > 10:
        stretched = np.clip((red - p_low) * (255.0 / (p_high - p_low)), 0, 255)
    else:
        stretched = red
    out = stretched.astype(np.uint8)
    return Image.fromarray(out, mode="L").convert("RGB")


def split_horizontal_halves(img: Image.Image, overlap_ratio: float = 0.04) -> tuple[Image.Image, Image.Image]:
    """Split a 2-column lottery sheet (slots 1-40 | 41-80) into two crisp halves.

    Improves handwriting accuracy AND keeps image tokens comfortably inside 8 GB VRAM.
    """
    w, h = img.size
    mid = w // 2
    pad = int(w * overlap_ratio)
    left = img.crop((0, 0, min(w, mid + pad), h))
    right = img.crop((max(0, mid - pad), 0, w, h))
    return left, right


def to_jpeg_b64(img: Image.Image, quality: int = 85) -> str:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def prepare_for_ocr(
    path: str | Path,
    *,
    max_side: int = 1280,
    strip_watermark: bool = False,
    jpeg_quality: int = 85,
) -> str:
    img = load_image(path)
    if strip_watermark:
        img = strip_yellow_watermark(img)
    img = resize_max(img, max_side=max_side)
    return to_jpeg_b64(img, quality=jpeg_quality)
