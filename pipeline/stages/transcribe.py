"""Stage 3 — TRANSCRIBE: use the .srt if present, else faster-whisper (small/int8/VAD)."""

from __future__ import annotations

import os

from ctx import Context
from srt import parse_srt
from util import log, run as run_command, save_json


def is_done(ctx: Context) -> bool:
    return ctx.get("transcript") is not None and ctx.stage_done("transcribe")


def run(ctx: Context):
    srt = ctx.srt_path()
    if srt:
        segments = parse_srt(srt)
        if segments:
            log.info("transcript from subtitles: %d segments", len(segments))
            ctx.set("transcript", segments)
            ctx.report(stage="transcribe",
                       message=f"Loaded transcript from subtitles ({len(segments)} segments)")
            return
        log.warning("srt present but unparseable → falling back to Whisper")

    src = ctx.source_path()
    audio = ctx.workdir / "audio16k.wav"
    ctx.report(stage="transcribe", message="Extracting 16 kHz mono audio")
    run_command(["ffmpeg", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
         "-c:a", "pcm_s16le", str(audio)])

    from faster_whisper import WhisperModel  # deferred heavy import

    lang = ctx.settings.get("language", "en")
    language = None if lang in ("", "auto") else lang
    threads = max(2, os.cpu_count() or 2)
    log.info("whisper small int8, language=%s, threads=%d", language or "auto", threads)
    ctx.report(stage="transcribe", message="Transcribing with faster-whisper (small, int8, VAD)")
    model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=threads)
    segments_iter, info = model.transcribe(
        str(audio), language=language, vad_filter=True, beam_size=5,
    )
    segments = [
        {"start": round(float(s.start), 2), "end": round(float(s.end), 2),
         "text": " ".join((s.text or "").split())}
        for s in segments_iter
        if (s.text or "").strip()
    ]
    audio.unlink(missing_ok=True)
    if not segments:
        raise RuntimeError("transcription produced no speech — check the source file")
    ctx.set("transcript", segments)
    ctx.set("transcript_language", getattr(info, "language", language))
    log.info("whisper: %d segments, detected language %s", len(segments), getattr(info, "language", "?"))
    ctx.report(stage="transcribe", message=f"Transcribed {len(segments)} segments")
