"""Base class + shared helpers for LLM providers."""

from __future__ import annotations

import abc
import json
import re
from typing import Optional

from util import strip_code_fences  # pipeline/ is on sys.path (flat module)


class ProviderUnavailable(RuntimeError):
    """Persistent quota or service error. Stage fallbacks must not retry it."""


class LLMError(RuntimeError):
    pass


class BaseProvider(abc.ABC):
    """generate() returns raw model text.

    images: optional list of (bytes, mime_type) tuples — vision requests.
    json_mode: ask for a strict JSON document when the backend supports it.
    """

    @abc.abstractmethod
    def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        images: Optional[list[tuple[bytes, str]]] = None,
        json_mode: bool = False,
        temperature: float = 0.35,
        max_tokens: int = 8192,
    ) -> str: ...

    def generate_json(self, prompt: str, **kw) -> str:
        """generate() with json_mode + tolerant fence stripping; validates it parses."""
        kw.setdefault("json_mode", True)
        raw = strip_code_fences(self.generate(prompt, **kw))
        try:
            json.loads(raw)
            return raw
        except ValueError:
            # One repair attempt: ask the model to fix its own output.
            repair = (
                "The following was supposed to be a single valid JSON document but it "
                "failed to parse. Return ONLY the corrected JSON, nothing else.\n\n"
                + raw[:12000]
            )
            fixed = strip_code_fences(self.generate(repair, json_mode=False, temperature=0.0))
            json.loads(fixed)  # raises ValueError → caller handles
            return fixed


def extract_json(text: str):
    """Parse JSON from a model reply; tolerates leading prose by slicing the
    first balanced {...} or [...] block."""
    t = strip_code_fences(text)
    try:
        return json.loads(t)
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = t.find(opener)
        if start == -1:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(t)):
            c = t[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == opener:
                depth += 1
            elif c == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:i + 1])
                    except ValueError:
                        break
    raise LLMError(f"could not extract JSON from model reply: {t[:200]!r}")
