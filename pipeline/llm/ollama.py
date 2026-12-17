"""Ollama provider — local swap-in (e.g. a bigger machine or LAN box).

Set repo variable LLM_PROVIDER=ollama, optionally OLLAMA_URL / OLLAMA_MODEL.
Free by definition; no rate-limit pacing needed on localhost.
"""

from __future__ import annotations

import base64
import logging

import requests

from .base import BaseProvider, LLMError

log = logging.getLogger("autorecap")


class OllamaProvider(BaseProvider):
    def __init__(self, base_url: str, model: str):
        self.base_url = (base_url or "http://localhost:11434").rstrip("/")
        self.model = model or "llama3.2"

    def generate(self, prompt, *, system=None, images=None, json_mode=False,
                 temperature=0.35, max_tokens=8192) -> str:
        message: dict = {"role": "user", "content": prompt}
        if images:
            message["images"] = [base64.b64encode(b).decode() for b, _ in images]
        messages = ([{"role": "system", "content": system}] if system else []) + [message]
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
            "format": "json" if json_mode else None,
        }
        body = {k: v for k, v in body.items() if v is not None}
        try:
            res = requests.post(f"{self.base_url}/api/chat", json=body, timeout=600)
        except requests.RequestException as e:
            raise LLMError(f"ollama unreachable at {self.base_url}: {e}") from e
        if res.status_code != 200:
            raise LLMError(f"ollama HTTP {res.status_code}: {res.text[:300]}")
        content = res.json().get("message", {}).get("content", "")
        if not content.strip():
            raise LLMError("ollama returned empty reply")
        return content
