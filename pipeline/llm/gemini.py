"""Gemini provider — raw REST (google generativelanguage API), free tier.
Pace calls, bound retries, and interrupt the whole analysis on persistent throttling.
"""

from __future__ import annotations

import base64
import logging
import time

import requests

from .base import BaseProvider, LLMError, ProviderUnavailable

log = logging.getLogger("autorecap")

MIN_INTERVAL_S = 4.5      # 15 RPM headroom
MAX_RETRIES = 4


class GeminiProvider(BaseProvider):
    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model: str):
        self.cache = None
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

        cache = self.cache if json_mode else None
        if cache:
            key = cache.key(self.model, body)
            saved = cache.entries.get(key)
            if isinstance(saved, str) and saved.strip():
                return saved

        last_err = None
        limited = False
        for attempt in range(MAX_RETRIES):
            if want_json:
                body["generationConfig"]["responseMimeType"] = "application/json"
            else:
                body["generationConfig"].pop("responseMimeType", None)
            self._pace()
            try:
                res = requests.post(
                    url, headers={"x-goog-api-key": self.api_key}, json=body, timeout=90,
                )
            except requests.RequestException as e:
                last_err = type(e).__name__
                if attempt + 1 < MAX_RETRIES:
                    time.sleep(5 * 2 ** attempt)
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
                if cache:
                    cache.remember(key, txt)
                return txt

            if res.status_code == 400 and want_json and "responseMimeType" in str(res.text):
                # Older model without JSON mode → retry once without it.
                want_json = False
                continue
            if res.status_code in (429, 500, 502, 503):
                limited |= res.status_code == 429
                last_err = f"HTTP {res.status_code}"
                retry = res.headers.get("retry-after", "")
                wait = max(8 * 2 ** attempt, int(retry) if retry.isdigit() else 0)
                if (attempt + 1 == MAX_RETRIES or wait > 90 or
                        (res.status_code == 429 and "perday" in res.text.lower())):
                    break
                log.warning("Gemini %s, retrying in %ds", last_err, wait)
                time.sleep(wait)
                continue
            if res.status_code == 403 and "API_KEY_INVALID" in res.text:
                raise LLMError("Gemini API key invalid")
            raise LLMError(f"gemini HTTP {res.status_code}: {res.text[:400]}")

        if limited:
            raise ProviderUnavailable("Gemini quota or rate limit reached (HTTP 429). "
                                      "Retry when quota is available.")
        raise ProviderUnavailable(f"Gemini unavailable ({last_err}). Retry later.")
