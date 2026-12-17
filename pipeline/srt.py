"""Minimal SRT parser → [{start, end, text}] (seconds)."""

from __future__ import annotations

import re
from pathlib import Path

_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)


def _ts(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def parse_srt(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8", errors="replace")
    segments: list[dict] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        # find the timing line (skip the optional index line)
        for i, ln in enumerate(lines):
            m = _TIME_RE.search(ln)
            if m:
                start = _ts(*m.groups()[:4])
                end = _ts(*m.groups()[4:])
                body = "\n".join(lines[i + 1:]).strip()
                if body:
                    segments.append({"start": round(start, 2), "end": round(end, 2),
                                     "text": re.sub(r"<[^>]+>", "", body)})
                break
    segments.sort(key=lambda s: s["start"])
    return segments
