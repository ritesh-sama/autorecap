#!/usr/bin/env python3
"""AutoRecap pipeline orchestrator — runs inside GitHub Actions.

Stages (see README): download → probe → transcribe → scenes → understand →
script → tts → visuals → assemble → metadata → upload.

Responsibilities:
  • fetch job + settings from the Worker (X-Pipeline-Secret)
  • run stages in order, reporting status/progress after each
  • idempotency: finished stages are skipped when their outputs exist
  • split mode: chain the next run at stage boundaries when a job could
    exceed the 6-hour Actions limit (see CHAIN_AFTER_MIN / split_mode setting)
  • review mode: stop at awaiting_review (video parked in Drive)
  • failures: report the failing stage + message, exit 1
"""

from __future__ import annotations

import importlib
import sys
import traceback
from pathlib import Path

# Make pipeline/ importable regardless of cwd (workflow runs from repo root).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import CHAIN_BOUNDARIES, STAGES, STAGE_PROGRESS, load  # noqa: E402
from ctx import Context  # noqa: E402
from status import WorkerClient  # noqa: E402
from util import log  # noqa: E402

STAGE_MODULES = {s: s for s in STAGES}
STAGE_MODULES["tts"] = "tts_stage"

# Stages that need the Drive work bundle to resume without the source file.
BUNDLE_STAGES = {"tts", "visuals", "assemble", "metadata"}
# These can only resume by re-cutting footage (section clips are local-only).
REDIRECT_TO_VISUALS = {"assemble", "metadata"}


def _import_stage(stage: str):
    return importlib.import_module(f"stages.{STAGE_MODULES[stage]}")


def _resume_setup(ctx: Context):
    """Pull bundle (+ narration) from Drive when starting mid-pipeline."""
    start = ctx.cfg.start_stage
    if not start or start == "download":
        return
    if start in REDIRECT_TO_VISUALS:
        log.info("stage '%s' cannot resume without local clips → starting at 'visuals'", start)
        ctx.cfg.start_stage = start = "visuals"
    if start == "upload":
        return  # needs only the job record + Drive video ids
    bundle = ctx.download_bundle()
    ctx.hydrate_from_bundle(bundle)
    narration = ctx.workdir / "narration.wav"
    if start in {"visuals"} and not narration.exists():
        nid = bundle.get("narration_drive_id")
        if not nid:
            raise RuntimeError(
                "narration.wav not in bundle — resume from 'tts' instead "
                "(the bundle is written after the TTS stage completes)."
            )
        log.info("downloading narration.wav from work folder")
        ctx.drive().download(nid, narration)


def _maybe_chain(ctx: Context, after_stage: str) -> bool:
    """Split mode: hand the remaining stages to a fresh Actions run."""
    nxt = CHAIN_BOUNDARIES.get(after_stage)
    if not nxt:
        return False
    mode = (ctx.settings.get("split_mode", "auto") or "auto").lower()
    if mode == "off":
        return False
    elapsed = ctx.elapsed_min
    if mode != "always" and elapsed <= ctx.cfg.chain_after_min:
        return False
    ctx.client.dispatch_next(nxt, STAGE_PROGRESS[nxt],
        message=(f"Chaining run: '{after_stage}' took {elapsed:.0f} min "
                 f"(split_mode={mode}) → next run starts at '{nxt}'"),
    )
    log.info("chained to stage %s", nxt)
    ctx.mark_terminal()  # this run ends cleanly; worker dispatches the next
    return True


def _after_tts_persist(ctx: Context):
    """Always persist narration + refreshed bundle so 'visuals' can resume."""
    narration = ctx.workdir / "narration.wav"
    if not narration.exists():
        return
    folder = ctx.drive().ensure_folder("AutoRecap Work")
    nid = ctx.drive().upload_file(
        folder, f"autorecap-narr-{ctx.cfg.job_id}.wav", narration, "audio/wav",
    )
    ctx.upload_bundle({"narration_drive_id": nid})


def main() -> int:
    cfg = load()
    client = WorkerClient(cfg.worker_url, cfg.pipeline_secret, cfg.job_id,
                          run_url=cfg.run_url)

    log.info("job %s | file %s | start stage '%s' | run %s",
             cfg.job_id, cfg.file_id, cfg.start_stage or "download",
             cfg.run_url or "-")
    jobcfg = client.get_config()
    job = jobcfg.get("job") or {}
    settings = jobcfg.get("settings") or {}
    ctx = Context(cfg, client, job, settings)

    start = cfg.start_stage or "download"
    try:
        _resume_setup(ctx)
    except Exception as e:  # noqa: BLE001
        client.report(status="failed", stage=start,
                      error=f"resume failed: {e}")
        ctx.mark_terminal()
        return 1

    start_idx = STAGES.index(start)
    client.report(status="running", stage=start,
                  message=f"Starting at stage '{start}'" if start != "download" else "Job started",
                  progress=STAGE_PROGRESS.get(start, 0))

    try:
        for stage in STAGES[start_idx:]:
            mod = _import_stage(stage)
            if ctx.stage_done(stage) and mod.is_done(ctx):
                log.info("stage %s already done — skipping", stage)
                continue
            ctx.stage_start(stage)
            if stage == "visuals" and not ctx.source_path():
                ctx.report(stage=stage, message="Restoring source video from Drive")
                ctx.drive().download(cfg.file_id, ctx.workdir / "source.mkv")
            mod.run(ctx)
            ctx.mark_done(stage)

            # Persist analysis as soon as the script exists (crash insurance).
            if stage == "script":
                ctx.upload_bundle()
                if _maybe_chain(ctx, "script"):
                    return 0
            if stage == "tts":
                _after_tts_persist(ctx)
                if _maybe_chain(ctx, "tts"):
                    return 0

            # Review mode: park in Drive and wait for human approval.
            if stage == "metadata" and settings.get("review_mode") == "1":
                from stages.upload import review_publish
                review_publish(ctx)
                ctx.mark_terminal()
                return 0

        # Auto mode reached the end (upload.run reported status=completed).
        ctx.mark_terminal()
        return 0

    except Exception as e:  # noqa: BLE001
        ctx.flush_analysis()
        from llm.base import ProviderUnavailable
        if isinstance(e, ProviderUnavailable):
            client.report(status="failed", stage=ctx.state.get("last_stage", "analysis"),
                          error=str(e), message="Analysis interrupted. Retry when Gemini is available.")
            ctx.mark_terminal()
            return 1
        # YouTube quota is a *handled* state: retry next day, not a failure.
        from stages.upload import QuotaError
        tb = traceback.format_exc()
        log.error("pipeline failed:\n%s", tb)
        if isinstance(e, QuotaError):
            client.report(
                status="upload_failed_quota",
                stage=ctx.state.get("last_stage", "upload"),
                error=str(e)[:900],
                message="YouTube upload quota hit — will retry on the next scheduled run",
            )
            ctx.mark_terminal()
            return 0
        if not client.terminal_reported:
            client.report(
                status="failed",
                stage=ctx.state.get("last_stage", "unknown"),
                error=f"{type(e).__name__}: {e}"[:990],
                message=f"Failed during {ctx.state.get('last_stage', '?')}",
            )
        ctx.mark_terminal()
        return 1


if __name__ == "__main__":
    sys.exit(main())
