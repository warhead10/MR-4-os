#!/usr/bin/env python3
"""Quick CLI to test Ollama vision OCR speed & accuracy on real store photos (.JPG/.HEIC).

Example:
  python scripts/test_ollama_ocr.py ~/photos/IMG_9676.HEIC --watermark
  python scripts/test_ollama_ocr.py ~/photos/IMG_0334.JPG --split-halves --max-side 1400
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import load_image, prepare_for_ocr, resize_max, split_horizontal_halves, strip_yellow_watermark, to_jpeg_b64


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", help="Path to JPG/PNG/HEIC store photo")
    parser.add_argument("--prompt", default="Extract all printed numbers and labels as clean JSON.", help="OCR prompt")
    parser.add_argument("--model", default=None, help="Override Ollama model (default from .env)")
    parser.add_argument("--max-side", type=int, default=1280)
    parser.add_argument("--watermark", action="store_true", help="Strip yellow Texas Lottery watermark")
    parser.add_argument("--split-halves", action="store_true", help="Split 2-column lottery sheet into left/right")
    args = parser.parse_args()

    path = Path(args.image).expanduser().resolve()
    if not path.exists():
        raise SystemExit(f"File not found: {path}")

    health = await ollama_client.health()
    print(f"Ollama reachable={health.get('reachable')} model_installed={health.get('model_installed')}")

    if args.split_halves:
        img = load_image(path)
        if args.watermark:
            img = strip_yellow_watermark(img)
        left, right = split_horizontal_halves(img)
        images = [to_jpeg_b64(resize_max(left, args.max_side)), to_jpeg_b64(resize_max(right, args.max_side))]
    else:
        images = [prepare_for_ocr(path, max_side=args.max_side, strip_watermark=args.watermark)]

    for idx, b64 in enumerate(images, 1):
        label = f"half {idx}/{len(images)}" if len(images) > 1 else "full image"
        print(f"\n--- Running OCR on {label} (~{len(b64)*3//4//1024} KB JPEG) ---")
        t0 = time.monotonic()
        _, raw, used = await ollama_client.chat_json(
            prompt=args.prompt,
            images_b64=[b64],
            model=args.model,
        )
        print(f"Model: {used} | Elapsed: {time.monotonic() - t0:.2f}s")
        print(raw[:2000])


if __name__ == "__main__":
    asyncio.run(main())
