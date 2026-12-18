"""Stage 9 — ASSEMBLE: concat section clips, mix in narration (optionally duck
original audio / add soft music / burn subtitles), verify final length within
±10 % of the runtime target, then free the source file (disk budget).
"""

from __future__ import annotations

from pathlib import Path

from ctx import Context
from util import ffprobe_duration, log, run as run_command, word_count


def _write_list(files: list[Path], workdir: Path) -> Path:
    lst = workdir / "final_concat.txt"
    lst.write_text("".join(f"file '{f.resolve()}'\n" for f in files), encoding="utf-8")
    return lst


def is_done(ctx: Context) -> bool:
    final = ctx.outdir / "final.mp4"
    return final.exists() and ctx.stage_done("assemble")


def _build_narration_srt(ctx: Context, out: Path) -> Path | None:
    """Sentence-chunked subtitles of the NARRATION timed over the recap video."""
    script = ctx.get("script")
    durs = ctx.get("section_durs")
    if not (script and durs):
        return None
    lines = []
    t = 0.0
    for si, (sec, dur) in enumerate(zip(script["sections"], durs)):
        text = " ".join(str(sec["text"]).split())
        # split into ~42-char cues at sentence/space boundaries
        words, cues, cur = text.split(), [], ""
        for w in words:
            if len(cur) + len(w) + 1 > 42 and cur:
                cues.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            cues.append(cur)
        if not cues:
            continue
        per = float(dur) / len(cues)
        for ci, cue in enumerate(cues):
            a = t + ci * per
            b = a + per
            idx = len(lines) + 1
            def ts(x: float) -> str:
                ms = int(round((x - int(x)) * 1000))
                s = int(x)
                h, rem = divmod(s, 3600)
                m, sec = divmod(rem, 60)
                return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"
            lines.append(f"{idx}\n{ts(a)} --> {ts(b)}\n{cue}\n")
        t += float(dur)
    if not lines:
        return None
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def run(ctx: Context):
    section_videos = [Path(p) for p in (ctx.get("section_videos") or [])]
    if not section_videos or not all(p.exists() for p in section_videos):
        raise RuntimeError("section clips missing — visuals stage must run first")
    narration = ctx.workdir / "narration.wav"
    if not narration.exists():
        raise RuntimeError("narration.wav missing — tts stage must run first")

    muxed = ctx.workdir / "muxed.mp4"
    ctx.report(stage="assemble", message="Concatenating section clips")
    if not muxed.exists():
        run_command(["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", str(_write_list(section_videos, ctx.workdir)),
             "-c", "copy", str(muxed)], capture=True)

    narr_dur = ffprobe_duration(narration)
    final = ctx.outdir / "final.mp4"
    action = (ctx.get("script") or {}).get("action_cut")
    duck = not action and ctx.settings.get("duck_original") == "1"
    music_on = ctx.settings.get("background_music") == "1"
    subs_on = ctx.settings.get("subtitles") == "1"
    bgm = Path(__file__).resolve().parent.parent / "assets" / "bgm.mp3"
    music_on = music_on and bgm.exists()

    ctx.report(stage="assemble", message="Mixing narration and encoding final video")

    cmd = ["ffmpeg", "-y", "-i", str(muxed), "-i", str(narration)]
    if music_on:
        cmd += ["-i", str(bgm)]
    filter_parts: list[str] = []
    if duck or music_on:
        # amix inputs: narration first (duration=first → narration drives length),
        # optional original audio at 8 %, optional music at 12 %.
        labels: list[str] = []
        filter_parts.append("[1:a]asplit=2[a1][voice]" if duck else "[1:a]anull[a1]")
        labels.append("[a1]")
        if duck:
            filter_parts.append("[0:a]volume=0.08[bed]")
            filter_parts.append("[bed][voice]sidechaincompress=threshold=0.015:ratio=8:"
                                "attack=5:release=350:detection=rms[a0]")
            labels.append("[a0]")
        if music_on:
            filter_parts.append("[2:a]volume=0.12[a2]")
            labels.append("[a2]")
        filter_parts.append(
            "".join(labels) +
            f"amix=inputs={len(labels)}:duration=first:"
            "dropout_transition=0:normalize=0[aout]"
        )
        maps = ["-map", "0:v", "-map", "[aout]"]
    else:
        maps = ["-map", "0:v", "-map", "1:a"]

    vf = None
    if subs_on:
        srt = _build_narration_srt(ctx, ctx.workdir / "narration.srt")
        if srt:
            vf = (f"subtitles={srt}:force_style="
                  "'FontSize=16,Outline=1,MarginV=24'")

    cmd += maps
    if vf:
        # burning subtitles requires re-encode
        cmd += ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "copy"]
    cmd += ["-c:a", "aac", "-b:a", "160k"]
    if filter_parts:
        cmd += ["-filter_complex", ";".join(filter_parts)]
    cmd += ["-t", f"{narr_dur:.3f}", "-movflags", "+faststart", str(final)]
    run_command(cmd, capture=True)

    muxed.unlink(missing_ok=True)

    # Verify recap length against the target (±10 %).
    actual = ffprobe_duration(final)
    target = ctx.get("script")["edit_sec"] if action else ctx.target_sec
    if target > 0:
        drift = abs(actual - target) / target
        if drift > 0.10:
            raise RuntimeError(
                f"final length {actual:.0f}s deviates {drift * 100:.0f}% from target "
                f"{target:.0f}s (±10% required) — the script/narration came out too "
                f"long or short; retry the job"
            )
        log.info("final %.1fs vs target %.1fs (%.1f%% drift)", actual, target, drift * 100)

    # Free the biggest file once nothing downstream needs the raw source.
    src = ctx.source_path()
    if src:
        src.unlink(missing_ok=True)
        for extra in ctx.workdir.glob("source.*"):
            extra.unlink(missing_ok=True)

    script = ctx.get("script") or {}
    ctx.set("final_path", str(final))
    ctx.set("final_duration", round(actual, 2))
    ctx.report(stage="assemble",
               message=f"Final video {actual / 60:.1f} min "
                       f"(target {target / 60:.1f} min), "
                       f"{word_count(' '.join(s.get('text', '') for s in script.get('sections', [])))} words narrated")
