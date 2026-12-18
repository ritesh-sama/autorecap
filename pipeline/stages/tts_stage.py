"""Stage 7 — TTS: synthesize each section with Kyutai Pocket TTS (calm voice),
apply speed + loudness normalization, record exact per-section durations,
concatenate → narration.wav. Idempotent: reuses existing segment files.
"""

from __future__ import annotations

import hashlib
import re

from ctx import Context
from util import ffprobe_duration, log, run as run_command, save_json


def is_done(ctx: Context) -> bool:
    return (ctx.get("section_durs") is not None
            and (ctx.workdir / "narration.wav").exists()
            and ctx.stage_done("tts"))


def _lines(text):
    # Keep initials and honorifics with the next word.
    chunks = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9“"])', text.strip())
    lines = []
    for chunk in chunks:
        if lines and re.search(r'\b(?:[A-Z]|Mr|Mrs|Ms|Dr|Prof|St|Sr|Jr)\.$', lines[-1]):
            lines[-1] += " " + chunk
        else:
            lines.append(chunk)
    return lines


def run(ctx: Context):
    script = ctx.get("script")
    if not script:
        raise RuntimeError("no script — script stage must run first")
    sections = script["sections"]
    tts_dir = ctx.workdir / "tts"
    tts_dir.mkdir(exist_ok=True)
    speed = float(ctx.settings.get("speed", "1.0") or 1.0)

    backend = ctx.tts()
    durs: list[float] = []
    files = []
    for i, sec in enumerate(sections):
        ctx.report(stage="tts", message=f"Narrating section {i + 1}/{len(sections)}")
        lines = []
        for j, text in enumerate(_lines(str(sec["text"]))):
            key = hashlib.sha256(f"{speed}:{text}".encode()).hexdigest()[:16]
            out = tts_dir / f"line_{i:03d}_{j:03d}_{key}.wav"
            if not out.exists() or out.stat().st_size <= 1000:
                backend.synthesize_wav(text, out, speed=speed)
            dur = ffprobe_duration(out)
            if dur <= 0:
                raise RuntimeError(f"Empty narration in section {i+1}, line {j+1}")
            lines.append({"text": text, "seconds": dur})
            files.append(out)
        sec["spoken_lines"] = lines
        durs.append(sum(line["seconds"] for line in lines))
    ctx.set("script", script)
    concat_list = tts_dir / "list.txt"
    concat_list.write_text("".join(f"file '{p.name}'\n" for p in files), encoding="utf-8")
    narration = ctx.workdir / "narration.wav"
    run_command(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
         "-c", "copy", str(narration)])
    total = ffprobe_duration(narration)
    ctx.set("section_durs", durs)
    ctx.set("narration_duration", round(total, 3))
    save_json(ctx.workdir / "sections_meta.json",
              [{"i": i, "dur": d, "movie_start": s["movie_start"],
                "movie_end": s["movie_end"]}
               for i, (d, s) in enumerate(zip(durs, sections))])
    log.info("narration.wav %.1fs in %d clips", total, len(durs))
    ctx.report(stage="tts",
               message=f"Narration ready: {total/60:.1f} min over {len(durs)} sections")
