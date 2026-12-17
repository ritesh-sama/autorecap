"""Gemini provider — raw REST (google generativelanguage API), free tier.

Free-tier discipline (as of Dec 2026):
  • default model gemini-3.5-flash-lite ≈ 15 RPM / 500 req/day per project
  • we pace requests ≥ 4.5 s apart and back off exponentially on 429/5xx
  • daily budget is comfortable: ~90 calls for a full 2-hour movie
"""

from __future__ import annotations

import base64
import logging
import time

import requests

from .base import BaseProvider, LLMError

log = logging.getLogger("autorecap")

MIN_INTERVAL_S = 4.5      # 15 RPM headroom
MAX_RETRIES = 6


class GeminiProvider(BaseProvider):
    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model
        self._last_call = 0.0

    def _pace(self):
        delta = time.time() - self._last_call
        if delta < MIN_INTERVAL_S:
            time.sleep(MIN_INTERVAL_S - delta)
        self._last_call = time.time()

    def generate(self, prompt, *, system=None, images=None, json_mode=False,
                 temperature=0.35, max_tokens=8192) -> str:
        parts: list[dict] = []
        if images:
            for data, mime in images:
                parts.append({"inline_data": {"mime_type": mime,
                                              "data": base64.b64encode(data).decode()}})
            parts.append({"text": prompt})
        else:
            parts.append({"text": prompt})

        body: dict = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        want_json = json_mode
        url = self.ENDPOINT.format(model=self.model)

        last_err = None
        for attempt in range(MAX_RETRIES):
            if want_json:
                body["generationConfig"]["responseMimeType"] = "application/json"
            else:
                body["generationConfig"].pop("responseMimeType", None)
            self._pace()
            try:
                res = requests.post(
                    f"{url}?key={self.api_key}", json=body, timeout=180,
                )
            except requests.RequestException as e:
                last_err = f"network: {e}"
                time.sleep(min(60, 2 ** attempt * 5))
                continue

            if res.status_code == 200:
                data = res.json()
                try:
                    cand = data["candidates"][0]
                except (KeyError, IndexError):
                    raise LLMError(f"empty candidates: {str(data)[:300]}")
                if cand.get("finishReason") == "SAFETY":
                    raise LLMError("blocked by safety filters")
                txt = "".join(
                    p.get("text", "") for p in cand.get("content", {}).get("parts", [])
                )
                if not txt.strip():
                    raise LLMError(f"empty reply: {str(cand)[:300]}")
                return txt

            if res.status_code == 400 and want_json and "responseMimeType" in str(res.text):
                # Older model without JSON mode → retry once without it.
                want_json = False
                continue
            if res.status_code in (429, 500, 502, 503):
                wait = min(90, 2 ** attempt * 8)
                ra = res.headers.get("retry-after")
                if ra and ra.isdigit():
                    wait = max(wait, int(ra))
                log.warning("gemini %s → sleeping %ss (attempt %d)",
                            res.status_code, wait, attempt + 1)
                time.sleep(wait)
                last_err = f"HTTP {res.status_code}: {res.text[:200]}"
                continue
            if res.status_code == 403 and "API_KEY_INVALID" in res.text:
                raise LLMError("Gemini API key invalid")
            raise LLMError(f"gemini HTTP {res.status_code}: {res.text[:400]}")

        raise LLMError(f"gemini retries exhausted: {last_err}")
