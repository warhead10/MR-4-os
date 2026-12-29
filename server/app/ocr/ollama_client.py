from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import settings


class OllamaError(RuntimeError):
    pass


def _parse_json_with_recovery(text: str) -> Any:
    clean = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    clean = clean.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        if clean.startswith("["):
            last = clean.rfind("}")
            if last != -1:
                return json.loads(clean[: last + 1] + "]")
        raise


class OllamaClient:
    """Two-stage local OCR client tuned for RTX 3070 8 GB VRAM.

    When configured with a dedicated OCR model (default: ``glm-ocr``):
      Stage 1: ``glm-ocr`` extracts faithful Markdown/HTML tables from the image (no thinking loops!).
      Stage 2: ``qwen2.5-coder:7b`` converts the raw OCR text into strict schema-validated JSON.

    When configured with a general VLM (e.g. ``qwen3-vl:8b-instruct``):
      Calls the VLM directly in a single step with strict JSON schema.
    """

    def __init__(self) -> None:
        self.base_url = settings.ollama_url.rstrip("/")

    def _is_dedicated_ocr_model(self, model_name: str) -> bool:
        m = model_name.lower()
        return any(tag in m for tag in ("glm-ocr", "deepseek-ocr", "lightonocr", "olmocr"))

    async def health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                tags_resp = await client.get(f"{self.base_url}/api/tags")
                tags_resp.raise_for_status()
                models = [m.get("name") for m in tags_resp.json().get("models", [])]

                ps_resp = await client.get(f"{self.base_url}/api/ps")
                running = ps_resp.json().get("models", []) if ps_resp.status_code == 200 else []
                return {
                    "reachable": True,
                    "url": self.base_url,
                    "configured_model": settings.ollama_model,
                    "json_model": settings.ollama_json_model,
                    "model_installed": any(
                        m == settings.ollama_model or (m and m.startswith(settings.ollama_model))
                        for m in models
                    ),
                    "models": models,
                    "running": [
                        {
                            "name": m.get("name"),
                            "size_vram": m.get("size_vram"),
                            "size": m.get("size"),
                        }
                        for m in running
                    ],
                }
        except Exception as exc:
            return {
                "reachable": False,
                "url": self.base_url,
                "configured_model": settings.ollama_model,
                "error": str(exc),
            }

    async def unload_model(self, model_name: str) -> None:
        """Best-effort unload so the next model in our two-stage pipeline gets 100% GPU VRAM."""
        if not model_name:
            return
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(
                    f"{self.base_url}/api/generate",
                    json={"model": model_name, "prompt": "", "keep_alive": 0, "stream": False},
                )
        except Exception:
            pass

    async def ocr_extract_text(
        self,
        *,
        images_b64: list[str],
        task_prompt: str = "Table Recognition:",
        model: str | None = None,
        keep_alive: str | int = 0,
    ) -> tuple[str, str]:
        """Stage 1: Run dedicated OCR model on 1+ images and return combined raw OCR text/HTML."""
        chosen_model = model or settings.ollama_model
        chunks: list[str] = []
        async with httpx.AsyncClient(timeout=settings.ollama_timeout_seconds) as client:
            for idx, b64 in enumerate(images_b64, 1):
                resp = await client.post(
                    f"{self.base_url}/api/chat",
                    json={
                        "model": chosen_model,
                        "stream": False,
                        "keep_alive": keep_alive,
                        "messages": [{"role": "user", "content": task_prompt, "images": [b64]}],
                        "options": {
                            "temperature": 0,
                            "num_ctx": settings.ollama_num_ctx,
                            "num_predict": 4096,
                        },
                    },
                )
                if resp.status_code != 200:
                    raise OllamaError(f"Ollama OCR HTTP {resp.status_code}: {resp.text[:400]}")
                text = (resp.json().get("message") or {}).get("content", "") or ""
                if not text.strip():
                    raise OllamaError(f"{chosen_model} returned empty OCR text for page {idx}.")
                chunks.append(f"<!-- PAGE {idx} -->\n{text}" if len(images_b64) > 1 else text)
        return "\n\n".join(chunks), chosen_model

    async def text_to_json(
        self,
        *,
        prompt: str,
        ocr_text: str,
        schema: dict[str, Any] | None = None,
        model: str | None = None,
        num_ctx: int | None = None,
        retry_on_parse_fail: bool = True,
    ) -> tuple[Any, str, str]:
        """Stage 2: Structure raw OCR text/HTML into strict schema-validated JSON."""
        chosen_model = model or settings.ollama_json_model
        full_prompt = (
            f"{prompt}\n\n"
            "=== RAW OCR OUTPUT (HTML / TEXT) ===\n"
            f"{ocr_text}\n"
            "=== END RAW OCR OUTPUT ===\n\n"
            "Return ONLY valid JSON matching the schema. Do not invent missing rows."
        )
        payload: dict[str, Any] = {
            "model": chosen_model,
            "stream": False,
            "keep_alive": settings.ollama_keep_alive,
            "messages": [{"role": "user", "content": full_prompt}],
            "options": {
                "temperature": 0,
                "num_ctx": num_ctx or settings.ollama_num_ctx,
                "num_predict": 4096,
            },
        }
        if schema:
            payload["format"] = schema

        async with httpx.AsyncClient(timeout=settings.ollama_timeout_seconds) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            if resp.status_code != 200:
                raise OllamaError(f"Ollama JSON HTTP {resp.status_code}: {resp.text[:400]}")
            raw_text = (resp.json().get("message") or {}).get("content", "") or ""

        if not raw_text.strip():
            raise OllamaError(f"{chosen_model} returned empty JSON content.")

        try:
            return _parse_json_with_recovery(raw_text), raw_text, chosen_model
        except Exception as exc:
            if not retry_on_parse_fail:
                raise OllamaError(f"Failed to parse Ollama JSON: {exc}") from exc
            return await self.text_to_json(
                prompt=prompt + "\nCRITICAL: Valid JSON only, no markdown, no prose.",
                ocr_text=ocr_text,
                schema=schema,
                model=chosen_model,
                num_ctx=num_ctx,
                retry_on_parse_fail=False,
            )

    async def chat_json(
        self,
        *,
        prompt: str,
        images_b64: list[str],
        schema: dict[str, Any] | None = None,
        model: str | None = None,
        num_ctx: int | None = None,
        retry_on_parse_fail: bool = True,
    ) -> tuple[Any, str, str]:
        """Unified entry point used by all OCR handlers."""
        chosen_model = model or settings.ollama_model
        if self._is_dedicated_ocr_model(chosen_model):
            is_table = any(k in prompt.lower() for k in ("table", "row", "column", "sheet", "slot", "items"))
            task = "Table Recognition:" if is_table else "Text Recognition:"
            await self.unload_model(settings.ollama_json_model)
            ocr_text, ocr_used = await self.ocr_extract_text(
                images_b64=images_b64, task_prompt=task, model=chosen_model, keep_alive=0
            )
            parsed, json_raw, json_used = await self.text_to_json(
                prompt=prompt, ocr_text=ocr_text, schema=schema, num_ctx=num_ctx, retry_on_parse_fail=retry_on_parse_fail
            )
            return parsed, f"OCR ({ocr_used}):\n{ocr_text}\n\nJSON ({json_used}):\n{json_raw}", f"{ocr_used}+{json_used}"

        # Direct single-step VLM fallback (e.g. qwen3-vl:8b-instruct / qwen2.5vl:7b)
        payload: dict[str, Any] = {
            "model": chosen_model,
            "stream": False,
            "think": False,
            "keep_alive": settings.ollama_keep_alive,
            "messages": [{"role": "user", "content": prompt, "images": images_b64}],
            "options": {
                "temperature": 0,
                "num_ctx": num_ctx or settings.ollama_num_ctx,
                "num_predict": 4096,
            },
        }
        if schema:
            payload["format"] = schema

        async with httpx.AsyncClient(timeout=settings.ollama_timeout_seconds) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            if resp.status_code != 200:
                raise OllamaError(f"Ollama HTTP {resp.status_code}: {resp.text[:400]}")
            body = resp.json()

        msg = body.get("message", {}) or {}
        raw_text = msg.get("content", "") or ""
        if not raw_text.strip():
            raise OllamaError(
                f"Ollama returned empty content (done_reason={body.get('done_reason')}, "
                f"thinking_chars={len(msg.get('thinking') or '')})."
            )
        try:
            return _parse_json_with_recovery(raw_text), raw_text, chosen_model
        except Exception as exc:
            if not retry_on_parse_fail:
                raise OllamaError(f"Failed to parse Ollama JSON: {exc}") from exc
            return await self.chat_json(
                prompt=prompt + "\n\nCRITICAL: Return ONLY valid JSON matching the schema.",
                images_b64=images_b64,
                schema=schema,
                model=chosen_model,
                num_ctx=num_ctx,
                retry_on_parse_fail=False,
            )


ollama_client = OllamaClient()
