"""Groq free-plan provider using the Qwen vision model.

The model accepts at most three images per call. Stages read max_images and
split their batches accordingly. Free-plan quota is finite; never loop on it.
"""

from __future__ import annotations

import base64
import logging
import time

import requests

from .base import BaseProvider, LLMError, ProviderUnavailable

log = logging.getLogger("autorecap")


class GroqProvider(BaseProvider):
    ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
    # Free tier is 8K input tokens/minute; each image costs 2048 tokens.
    # Leave room for the long clip-review prompt and transcript context.
    max_images = 2
    model = "qwen/qwen3.8-27b"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.cache = None
        self._last_call = 0.0

    def generate(self, prompt, *, system=None, images=None, json_mode=False,
                 temperature=0.35, max_tokens=8192) -> str:
        if images and len(images) > self.max_images:
            raise LLMError(f"Groq supports at most {self.max_images} images per request")
        content = [{"type": "text", "text": prompt}]
        for data, mime in images or []:
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                raise LLMError(f"Unsupported Groq image type: {mime}")
            content.append({"type": "image_url", "image_url": {
                "url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"}})
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        body = {"model": self.model, "messages": messages, "temperature": temperature,
                "max_completion_tokens": min(max_tokens, 8192)}
        if json_mode:
            body["response_format"] = {"type": "json_object"}

        cache = self.cache if json_mode else None
        if cache:
            key = cache.key(self.model, body)
            saved = cache.entries.get(key)
            if isinstance(saved, str) and saved.strip():
                return saved

        for attempt in range(3):
            # Keep requests below the free plan's 10 RPM; server limits still win.
            delay = 6.5 - (time.monotonic() - self._last_call)
            if delay > 0:
                time.sleep(delay)
            self._last_call = time.monotonic()
            try:
                res = requests.post(self.ENDPOINT, json=body, timeout=90,
                                    headers={"Authorization": f"Bearer {self.api_key}"})
            except requests.RequestException as exc:
                if attempt == 2:
                    raise ProviderUnavailable(f"Groq network unavailable: {type(exc).__name__}") from exc
                time.sleep(3 * (attempt + 1))
                continue
            if res.status_code == 200:
                try:
                    reply = res.json()["choices"][0]["message"]["content"]
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    raise LLMError("Groq returned an invalid response") from exc
                if not isinstance(reply, str) or not reply.strip():
                    raise LLMError("Groq returned an empty response")
                if cache:
                    cache.remember(key, reply)
                return reply
            if res.status_code in (429, 500, 502, 503, 504):
                if res.status_code == 429 and ("daily" in res.text.lower() or
                                                "per day" in res.text.lower()):
                    break
                retry_after = res.headers.get("retry-after", "")
                wait = max(5 * (attempt + 1), int(retry_after) if retry_after.isdigit() else 0)
                if attempt == 2 or wait > 60:
                    break
                log.warning("Groq HTTP %d, retrying in %ds", res.status_code, wait)
                time.sleep(wait)
                continue
            if res.status_code in (401, 403):
                raise LLMError(f"Groq authentication or model access failed (HTTP {res.status_code})")
            raise LLMError(f"Groq HTTP {res.status_code}: {res.text[:300]}")
        raise ProviderUnavailable(f"Groq rate limit or service unavailable (HTTP {res.status_code}). "
                                  "Retry when free quota is available.")
