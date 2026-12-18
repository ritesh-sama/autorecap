"""Stage 8 — VISUALS: per recap section, pick scenes whose captions match the
section text (TF-IDF cosine), fall back to evenly spaced/nearest scenes, cut
clips that sum to the section's narration duration, encode uniformly at
1080p/30fps `veryfast` (auto-fallback to 720p if a benchmark says the encoder
can't keep up), strip original audio (or keep it at 8 % when duck_original=1).

Disk discipline: scene frames are deleted at the end of the stage; the source
file is deleted at the end of assemble.
"""

from __future__ import annotations

import math
import re
import shutil
import time
from pathlib import Path

from ctx import Context
from util import ffprobe_duration, log, run as run_command, save_json

_STOP = {
    "the", "a", "an", "and", "or", "but", "of", "to", "in", "on", "at", "for",
    "with", "as", "by", "from", "is", "are", "was", "were", "it", "its", "this",
    "that", "they", "them", "he", "she", "his", "her", "their", "we", "you",
    "not", "no", "then", "when", "while", "into", "out", "up", "down", "over",
    "under", "at", "be", "been", "have", "has", "had", "do", "does", "did",
    "will", "would", "can", "could", "so", "if", "than", "there", "here",
    "what", "which", "who", "whom", "how", "why", "all", "each", "every",
    "about", "after", "before", "between", "through", "during", "one", "two",
}


def _tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z']+", (text or "").lower()):
        w = w.replace("'", "")           # detective's → detectives (matches queries)
        if len(w) > 2 and w not in _STOP:
            out.append(w)
    return out


def _rank(section_text: str, scenes: list[dict]) -> list[tuple[float, dict]]:
    """TF-IDF cosine(section, caption); un-captioned scenes get a neutral score."""
    docs = [_tokens(section_text)] + [_tokens(s.get("caption", "")) for s in scenes]
    n_docs = len(docs)
    df: dict[str, int] = {}
    for toks in docs:
        for t in set(toks):
            df[t] = df.get(t, 0) + 1
    def vec(toks: list[str]) -> dict[str, float]:
        v: dict[str, float] = {}
        for t in toks:
            if t not in df:
                continue
            tf = toks.count(t)
            v[t] = tf * math.log((1 + n_docs) / (1 + df[t]) + 1)
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {k: x / norm for k, x in v.items()}
    q = vec(docs[0])
    scored = []
    for i, s in enumerate(scenes):
        d = vec(docs[i + 1])
        score = sum(q.get(k, 0.0) * d.get(k, 0.0) for k in set(q) | set(d))
        scored.append((score, s))
    return sorted(scored, key=lambda x: -x[0])


def _benchmark_resolution(src: Path, workdir: Path) -> int:
    """Return target height (1080 or 720) from a 2-second encode benchmark."""
    test = workdir / "bench.mp4"
    t0 = time.time()
    run_command(["ffmpeg", "-y", "-ss", "5", "-t", "2", "-i", str(src), "-an",
         "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,"
                "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=30",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", str(test)], capture=True, check=False)
    took = time.time() - t0
    test.unlink(missing_ok=True)
    # > 2.5 s of CPU for 2 s of video → we'd never finish; drop to 720p.
    if took > 5.0:
        log.info("encode benchmark %.1fs/2s → falling back to 720p", took)
        return 720
    log.info("encode benchmark %.1fs/2s → using 1080p", took)
    return 1080


def _cut(src: Path, out: Path, start: float, length: float, height: int,
         duck: bool) -> None:
    w = 1920 if height == 1080 else 1280
    vf = (f"scale={w}:{height}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{height}:(ow-iw)/2:(oh-ih)/2,fps=30")
    cmd = ["ffmpeg", "-y", "-ss", f"{start:.2f}", "-t", f"{max(0.4, length):.2f}",
           "-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30"]
    if duck:
        cmd += ["-c:a", "aac", "-b:a", "96k", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd.append(str(out))
    run_command(cmd, capture=True)


def _concat(files: list[Path], out: Path, workdir: Path) -> None:
    lst = workdir / "concat_list.txt"
    lst.write_text("".join(f"file '{f.resolve()}'\n" for f in files), encoding="utf-8")
    run_command(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-c", "copy", str(out)], capture=True)


def is_done(ctx: Context) -> bool:
    secs = ctx.get("section_videos")
    return bool(secs) and all(Path(p).exists() for p in secs) and ctx.stage_done("visuals")


def run(ctx: Context):
    src = ctx.source_path()
    script = ctx.get("script")
    scenes = ctx.get("scenes") or []
    durs = ctx.get("section_durs")
    if not (src and script and durs):
        raise RuntimeError("visuals needs source, script and section_durs")
    if not scenes:
        raise RuntimeError("no scenes — scenes stage must run first")

    duck = ctx.settings.get("duck_original") == "1"
    height = _benchmark_resolution(src, ctx.workdir)
    clips_dir = ctx.workdir / "clips"
    clips_dir.mkdir(exist_ok=True)
    frames_dir = ctx.workdir / "frames"

    sections = script["sections"]
    section_videos: list[str] = []
    best_frame: tuple[float, str] = (-1.0, "")

    for i, (sec, narr_dur) in enumerate(zip(sections, durs)):
        ctx.report(stage="visuals",
                   message=f"Cutting footage for section {i + 1}/{len(sections)}")
        ms, me = float(sec["movie_start"]), float(sec["movie_end"])

        # Candidates: scenes overlapping the section's movie window.
        cands = [s for s in scenes
                 if min(s["end"], me) - max(s["start"], ms) >= 0.5]
        if not cands:
            # nearest scenes by distance to window center
            center = (ms + me) / 2
            cands = sorted(scenes, key=lambda s: abs((s["start"] + s["end"]) / 2 - center))[:8]

        ranked = _rank(str(sec.get("text", "")), cands)
        # Selection order: best caption match first, then even spacing fallback.
        ordered = [s for _, s in ranked]
        if len(ordered) > 1 and ranked and ranked[0][0] < 0.05:
            # captions were unhelpful → evenly spaced within candidates
            step = max(1, len(ordered) // 4)
            ordered = ordered[::step]

        chosen: list[tuple[dict, float]] = []
        remaining = float(narr_dur)
        for s in ordered:
            if remaining <= 0.05:
                break
            avail = float(s["end"]) - float(s["start"])
            if avail < 1.0:
                continue
            take = min(avail, remaining)
            if remaining < 1.2 and chosen:
                break
            chosen.append((s, take))
            remaining -= take

        if remaining > 0.1 and not chosen:  # ultra-short section edge case
            s = ordered[0] if ordered else scenes[0]
            chosen.append((s, min(float(s["end"]) - float(s["start"]), float(narr_dur))))

        # Track the strongest mid-film captioned frame for the thumbnail.
        mid = (ms + me) / 2
        for sc in cands:
            if sc.get("caption") and abs((sc["start"] + sc["end"]) / 2 - mid) < (me - ms + 30):
                score = len(_tokens(sc["caption"]))
                if score > best_frame[0]:
                    best_frame = (score, sc["frame"])

        sec_clips: list[Path] = []
        for ci, (s, take) in enumerate(chosen):
            out = clips_dir / f"s{i:03d}_c{ci:02d}.mp4"
            _cut(src, out, float(s["start"]), take, height, duck)
            sec_clips.append(out)
        if not sec_clips:
            raise RuntimeError(f"no clips produced for section {i + 1}")
        sec_out = ctx.workdir / f"sec_{i:03d}.mp4"
        _concat(sec_clips, sec_out, ctx.workdir)
        for f in sec_clips:
            f.unlink(missing_ok=True)
        section_videos.append(str(sec_out))
        actual = ffprobe_duration(sec_out)
        log.info("section %d video %.2fs (narration %.2fs)", i + 1, actual, narr_dur)

    # Save the chosen thumbnail source frame, then drop ALL frames (disk).
    thumb_src = ctx.outdir / "thumb_src.jpg"
    pick = best_frame[1] if best_frame[1] else (
        sorted(scenes, key=lambda s: abs((s["start"] + s["end"]) / 2 - ctx.duration / 2))
        or [{}])[0].get("frame", "")
    if pick and (frames_dir / pick).exists():
        shutil.copy2(frames_dir / pick, thumb_src)
    else:
        # last resort: grab the middle of the film
        run_command(["ffmpeg", "-y", "-ss", f"{ctx.duration / 2:.1f}", "-i", str(src),
             "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "4", str(thumb_src)],
            capture=True, check=False)
    shutil.rmtree(frames_dir, ignore_errors=True)

    ctx.set("section_videos", section_videos)
    save_json(ctx.workdir / "visuals.json",
              {"height": height, "duck": duck, "sections": section_videos})
    ctx.report(stage="visuals",
               message=f"Cut {len(section_videos)} section clips ({height}p, "
                       f"original audio {'ducked' if duck else 'stripped'})")
