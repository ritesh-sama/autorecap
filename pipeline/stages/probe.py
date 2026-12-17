"""Stage 2 — PROBE: runtime via ffprobe; compute target length + word budget."""

from __future__ import annotations

from ctx import Context
from util import ffprobe_duration, log


def is_done(ctx: Context) -> bool:
    return ctx.get("duration") and ctx.stage_done("probe")


def run(ctx: Context):
    src = ctx.source_path()
    if not src:
        raise RuntimeError("source file missing — download stage did not run")
    duration = ffprobe_duration(src)
    pct = max(5, min(60, int(float(ctx.settings.get("recap_percent", "20")))))
    target = duration * pct / 100.0
    # Calm voice ≈ 140 wpm (task spec).
    words = max(60, round(target / 60.0 * 140))
    ctx.set("duration", duration)
    ctx.set("target_sec", target)
    ctx.set("target_words", words)
    log.info("runtime %.1fs → target %.1fs (%d%%) ≈ %d words",
             duration, target, pct, words)
    ctx.report(stage="probe",
               message=f"Runtime {duration/60:.1f} min → recap target {target/60:.1f} min (~{words} words)")
