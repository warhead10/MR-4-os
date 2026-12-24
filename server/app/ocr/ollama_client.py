from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import settings


class OllamaError(RuntimeError):
    pass


def _parse_json_with_recovery(text: str) -> Any:
    clean = text.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        # Attempt recovery for truncated JSON arrays/objects
        if clean.startswith("["):
            last = clean.rfind("}")
            if last != -1:
                return json.loads(clean[: last + 1] + "]")
        raise


class OllamaClient:
    """Thin async client for Ollama /api/chat supporting vision + strict JSON schemas."""

    def __init__(self) -> None:
        self.base_url = settings.ollama_url.rstrip("/")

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
        """Call Ollama vision model and return (parsed_json, raw_text, model_used)."""
        chosen_model = model or settings.ollama_model
        payload: dict[str, Any] = {
            "model": chosen_model,
            "stream": False,
            "keep_alive": settings.ollama_keep_alive,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": images_b64,
                }
            ],
            "options": {
                "temperature": 0,
                "num_ctx": num_ctx or settings.ollama_num_ctx,
            },
        }
        if schema:
            payload["format"] = schema

        async with httpx.AsyncClient(timeout=settings.ollama_timeout_seconds) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            if resp.status_code != 200:
                raise OllamaError(f"Ollama HTTP {resp.status_code}: {resp.text[:400]}")
            raw_text = resp.json().get("message", {}).get("content", "")

        try:
            return _parse_json_with_recovery(raw_text), raw_text, chosen_model
        except Exception as exc:
            if not retry_on_parse_fail:
                raise OllamaError(f"Failed to parse Ollama JSON: {exc}") from exc
            # One tighter retry as documented in spec
            tight_prompt = prompt + "\n\nCRITICAL: Return ONLY valid JSON matching the schema. No prose, no markdown."
            return await self.chat_json(
                prompt=tight_prompt,
                images_b64=images_b64,
                schema=schema,
                model=chosen_model,
                num_ctx=num_ctx,
                retry_on_parse_fail=False,
            )


ollama_client = OllamaClient()
