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
    groups = []
    for sec in sections:
        if groups and "beat" in sec and groups[-1][0].get("beat") == sec["beat"]:
            groups[-1].append(sec)
        else:
            groups.append([sec])
    for i, group in enumerate(groups):
        sec = group[0]
        size = len(group)
        ctx.report(stage="tts", progress=65 + 14 * i // len(groups), message=f"Narrating passage {i + 1}/{len(groups)}")
        lines = []
        action = script.get("action_cut")
        for j, text in enumerate([" ".join(s["text"] for s in group)] if action else _lines(str(sec["text"]))):
            key = hashlib.sha256(f"{speed}:{text}".encode()).hexdigest()[:16]
            out = tts_dir / f"line_{i:03d}_{j:03d}_{key}.wav"
            if not out.exists() or out.stat().st_size <= 1000:
                backend.synthesize_wav(text, out, speed=speed)
            dur = ffprobe_duration(out)
            if dur <= 0:
                raise RuntimeError(f"Empty narration in section {i+1}, line {j+1}")
            if action:
                # Fit each complete line to a whole number of video frames.
                targets = [3.1 if s.get("pace") == "fast" else
                           3.95 if s.get("pace") == "slow" else script["shot_sec"]
                           for s in group]
                goal = sum(targets)
                dur_out = round(30 * max(3.*size, min(4.*size, max(dur / 1.2, min(goal, dur / .83))))) / 30
                pace = max(.83, dur / (dur_out - .06))
                if pace > 1.48:
                    # Recover from runaway synthesis without dropping a story beat.
                    log.warning("Retrying overlong passage %d", i+1)
                    retry = out.with_name(out.stem + "_retry.wav")
                    backend.synthesize_wav(text, retry, speed=speed)
                    dur = ffprobe_duration(retry)
                    if dur <= 0 or dur > 1.48 * (4 * size - .06):
                        raise RuntimeError(f"Narration passage {i+1} too long or empty after retry")
                    retry.replace(out)
                    dur_out = round(30 * max(3.*size, min(4.*size, max(dur / 1.2, min(goal, dur / .83))))) / 30
                    pace = max(.83, dur / (dur_out - .06))
                fitted = tts_dir / f"fit_{i:04d}.wav"
                run_command(["ffmpeg", "-y", "-i", str(out), "-af",
                             f"atempo={pace:.7f},aresample=24000,apad,atrim=end_sample={round(dur_out*24000)}",
                             "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(fitted)], capture=True)
                out, dur = fitted, dur_out
            lines.append({"text": text, "seconds": dur})
            files.append(out)
        if size == 1:
            sec["spoken_lines"] = lines
            durs.append(sum(line["seconds"] for line in lines))
        else:
            # Track clause boundaries by word weight within the measured recording.
            remaining = round(30 * dur)
            weights = [len(s["text"].split()) * target ** .5 for s, target in zip(group, targets)]
            for k, shot in enumerate(group):
                left = size-k-1
                frames = round(remaining * weights[k] / sum(weights[k:]))
                frames = max(90, remaining-120*left, min(120, remaining-90*left, frames))
                remaining -= frames
                shot["spoken_lines"] = [dict(text=shot["text"], seconds=frames/30)]
                durs.append(frames/30)
    if script.get("action_cut"):
        sections = [sec for sec in sections if sec["spoken_lines"]]
        durs = [d for d in durs if d > 0]
        if not sections:
            raise RuntimeError("No narration fits the selected shots")
        script["sections"] = sections
        script["word_count"] = sum(len(sec["text"].split()) for sec in sections)
        script["edit_sec"] = sum(durs)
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
    ctx.report(stage="tts", progress=79,
               message=f"Narration ready: {total/60:.1f} min over {len(durs)} sections")
