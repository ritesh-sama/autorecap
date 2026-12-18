"""Stage 7 — TTS: synthesize each section with Kyutai Pocket TTS (calm voice),
apply speed + loudness normalization, record exact per-section durations,
concatenate → narration.wav. Idempotent: reuses existing segment files.
"""

from __future__ import annotations

from ctx import Context
from util import ffprobe_duration, log, run as run_command, save_json


def is_done(ctx: Context) -> bool:
    return (ctx.get("section_durs") is not None
            and (ctx.workdir / "narration.wav").exists()
            and ctx.stage_done("tts"))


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
    for i, sec in enumerate(sections):
        out = tts_dir / f"seg_{i:03d}.wav"
        if out.exists() and out.stat().st_size > 1000:
            dur = ffprobe_duration(out)
        else:
            ctx.report(stage="tts",
                       message=f"Narrating section {i + 1}/{len(sections)}")
            dur = backend.synthesize_wav(str(sec["text"]).strip(), out, speed=speed)
        durs.append(round(dur, 3))
        log.info("section %d → %.2fs", i + 1, dur)

    concat_list = tts_dir / "list.txt"
    concat_list.write_text(
        "".join(f"file 'seg_{i:03d}.wav'\n" for i in range(len(sections))),
        encoding="utf-8",
    )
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
