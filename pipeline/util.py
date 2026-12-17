"""Small shared utilities: subprocess, ffprobe, JSON, logging."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
    force=True,
)
log = logging.getLogger("autorecap")


def run(cmd: list[str], *, check: bool = True, timeout: int | None = None,
        capture: bool = False) -> subprocess.CompletedProcess:
    """Run a command, log it, return CompletedProcess."""
    log.debug("exec: %s", " ".join(str(c) for c in cmd))
    t0 = time.time()
    proc = subprocess.run(
        [str(c) for c in cmd],
        check=False,
        timeout=timeout,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        text=capture,
    )
    log.debug("  → exit %s in %.1fs", proc.returncode, time.time() - t0)
    if check and proc.returncode != 0:
        tail = (proc.stderr or "")[-1500:] if capture else ""
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(str(c) for c in cmd[:6])}…\n{tail}")
    return proc


def ffprobe_duration(path: Path) -> float:
    proc = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(path)],
        capture=True,
    )
    data = json.loads(proc.stdout or "{}")
    return float(data["format"]["duration"])


def ffprobe_size(path: Path) -> int:
    proc = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=size",
         "-of", "json", str(path)],
        capture=True,
    )
    data = json.loads(proc.stdout or "{}")
    return int(data["format"].get("size", 0))


def word_count(text: str) -> int:
    return len([w for w in (text or "").split() if w.strip()])


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def load_json(path: Path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return default


def fmt_ts(seconds: float) -> str:
    """mm:ss or h:mm:ss for chapter lists."""
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def strip_code_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        if t.endswith("```"):
            t = t[: t.rfind("```")]
    return t.strip()
