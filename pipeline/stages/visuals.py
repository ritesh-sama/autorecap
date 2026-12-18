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
import numpy as np
import re
import shutil
import subprocess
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


def _plan_shots(scenes, sec, seconds, duration):
    """Pick one relevant shot per chronological slice of the source window."""
    lo, hi = max(0., float(sec["movie_start"])), min(duration, float(sec["movie_end"]))
    if hi <= lo:
        raise ValueError("Empty source window")
    # Reserve a frame for rounding and AAC padding. Use cumulative frame counts.
    frames = max(12, round(seconds * 30))
    count = math.ceil(frames / 87)
    # If the window is too short, use adjacent footage instead of looping it.
    missing = max(0., frames / 30 + count / 30 - (hi - lo))
    hi = min(duration, hi + missing)
    lo = max(0., min(lo, hi - (frames + count) / 30))
    text = str(sec.get("text", "")).split()
    chosen = []
    for j in range(count):
        a = lo + (hi - lo) * j / count
        b = lo + (hi - lo) * (j + 1) / count
        take = (round((j+1)*frames/count) - round(j*frames/count)) / 30
        words = text[j*len(text)//count:(j+1)*len(text)//count]
        options = [s for s in scenes if min(b, s["end"]) > max(a, s["start"])]
        center = (a+b)/2
        start = center - take/2
        if options:
            def score(pair):
                relevance, scene = pair
                left, right = max(a, scene["start"]), min(b, scene["end"])
                return (relevance, min(take, right-left), -abs((left+right)/2-center))
            _, best = max(_rank(" ".join(words), options), key=score)
            start = (max(a, best["start"]) + min(b, best["end"]) - take)/2
        start = max(0., min(duration-take, max(a, min(start, b-take))))
        chosen.append(({"start": start, "bounds": (a, b)}, take))
    return chosen


def _sync_shots(ctx, scenes, sec, seconds, duration):
    """Align measured speech boundaries with ordered, non-overlapping source shots."""
    lines = sec.get("spoken_lines")
    if not lines:
        return _plan_shots(scenes, sec, seconds, duration)
    lo, hi = max(0., sec["movie_start"]), min(duration, sec["movie_end"])
    frames = round(seconds * 30)
    total = sum(line["seconds"] for line in lines)
    if hi-lo < frames/30 + .1 or total <= 0:
        return _plan_shots(scenes, sec, seconds, duration)
    cues = []
    elapsed = prev = 0
    pending = ""
    for line in lines:
        elapsed += line["seconds"]
        boundary = round(frames * elapsed / total)
        pending += " " + line["text"]
        if boundary-prev < 12 or 0 < frames-boundary < 12:
            continue
        n = math.ceil((boundary-prev)/87)
        words = pending.split()
        for j in range(n):
            a = prev + round(j*(boundary-prev)/n)
            b = prev + round((j+1)*(boundary-prev)/n)
            phrase = " ".join(words[j*len(words)//n:(j+1)*len(words)//n])
            cues.append((a/30, (b-a)/30, phrase or pending, pending))
        prev, pending = boundary, ""
    if not cues or prev != frames:
        return _plan_shots(scenes, sec, seconds, duration)

    evidence = []
    def add(t, text, weight):
        if text and lo <= t <= hi:
            evidence.append((t, {"caption": text}, weight))
    for scene in scenes:
        add((scene["start"]+scene["end"])/2, scene.get("caption"), 1.)
    for row in ctx.get("transcript") or []:
        add((row["start"]+row["end"])/2, row.get("text"), .7)
    outline = ctx.get("outline") or {}
    for event in outline.get("events", []) if isinstance(outline, dict) else []:
        if isinstance(event, dict) and isinstance(event.get("t"), (float, int)):
            add(event["t"], event.get("desc"), .9)
    docs = [item[1] for item in evidence]
    cache = {}
    def scores(text):
        if text not in cache:
            cache[text] = {id(doc): value for value, doc in _rank(text, docs)}
        return cache[text]

    # Maximize combined relevance across all cuts. Uniform candidates ensure
    # there is a path even when no matching dialogue or caption exists.
    states = [(lo, 0., [])]
    for offset, take, phrase, sentence in cues:
        ideal = lo + (hi-lo)*(offset+take/2)/(frames/30) - take/2
        options = {ideal: 0.}
        local, whole = scores(phrase), scores(sentence)
        for t, doc, weight in evidence:
            score = weight*(.72*local[id(doc)] + .28*whole[id(doc)])
            if score < .055:
                continue
            x = min(hi-take, max(lo, t-take/2))
            options[x] = max(options.get(x, 0.), score)
        next_states = []
        for x, match in sorted(options.items()):
            prior = max((s for s in states if s[0] <= x+.00001),
                        key=lambda s:s[1], default=None)
            if prior is None:
                continue
            value = prior[1] + match - .18*abs(x-ideal)/(hi-lo)
            next_states.append((x+take, value, prior[2]+[(x,take)]))
        states = next_states
    path = max(states, key=lambda s:s[1])[2]
    result = []
    for j,(x,take) in enumerate(path):
        left = (sum(path[j-1])+x)/2 if j else lo
        right = (x+take+path[j+1][0])/2 if j+1<len(path) else hi
        result.append(({"start": x, "bounds": (left,right)}, take))
    return result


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


def _seen_before(samples, history):
    """Compare consecutive thumbnails, not just similar subjects or one frame."""
    if len(samples) < 3 or not history:
        return False
    past = np.concatenate(history)
    n = max(3, math.ceil(len(samples) * .6))
    if len(past) < n:
        return False
    for i in range(len(samples)-n+1):
        distances = np.abs(past[:len(past)-n+1] - samples[i]).mean(axis=1)
        for j in np.flatnonzero(distances < 6):
            if np.abs(past[j:j+n] - samples[i:i+n]).mean() < 5:
                return True
    return False


def _cut(src: Path, out: Path, start: float, length: float, height: int,
         duck: bool, bounds=None, history=None) -> None:
    w = 1920 if height == 1080 else 1280
    vf = (f"blackdetect=d=0.45:pix_th=0.06:pic_th=0.985,scale={w}:{height}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{height}:(ow-iw)/2:(oh-ih)/2,fps=30")
    cmd = ["ffmpeg", "-y", "-ss", f"{start:.2f}", "-t", f"{max(0.4, length):.2f}",
           "-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30"]
    if duck:
        cmd += ["-c:a", "aac", "-b:a", "96k", "-ac", "2"]
    else:
        cmd += ["-an"]
    if not duck:
        cmd[cmd.index("-vf")+1] += f",tpad=stop_mode=clone:stop_duration=0.2,trim=end_frame={round(length*30)}"
    cmd.append(str(out))
    # Sample the same decoded stream during encoding, without a second seek.
    preview = out.with_suffix(".gray")
    def render(x, dest, check):
        args = cmd.copy()
        args[3], args[-1] = f"{x:.4f}", str(dest)
        args += ["-map", "0:v:0", "-an", "-vf", "fps=4,scale=24:16,format=gray",
                 "-f", "rawvideo", str(preview)]
        try:
            proc = run_command(args, capture=True, check=check)
            if proc.returncode:
                return None
            samples = np.fromfile(preview, dtype=np.uint8).reshape(-1, 384).astype(np.int16)
            return samples, "black_start:" in proc.stderr
        finally:
            preview.unlink(missing_ok=True)

    samples, black = render(start, out, True)
    seen = history if history is not None else []
    if bounds and (black or _seen_before(samples, seen)):
        lo, hi = bounds
        tmp = out.with_suffix(".alternate.mp4")
        for alt in sorted((lo, hi-length, (lo+hi-length)/2), key=lambda x: -abs(x-start)):
            if alt < lo or alt + length > hi + .001 or abs(alt-start) < .4:
                continue
            result = render(alt, tmp, False)
            if result and not result[1] and not _seen_before(result[0], seen) and ffprobe_duration(tmp) >= length-.1:
                tmp.replace(out)
                samples = result[0]
                log.info("Replaced black or repeated shot at %.2fs with %.2fs", start, alt)
                break
            tmp.unlink(missing_ok=True)
    if len(samples):
        seen.append(samples)


def _concat(files: list[Path], out: Path, workdir: Path) -> None:
    lst = workdir / "concat_list.txt"
    lst.write_text("".join(f"file '{f.resolve()}'\n" for f in files), encoding="utf-8")
    run_command(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-c", "copy", str(out)], capture=True)


def is_done(ctx: Context) -> bool:
    secs = ctx.get("section_videos")
    return bool(secs) and all(Path(p).exists() for p in secs) and ctx.stage_done("visuals")


def _fit_narration(ctx, durs):
    """Measure the actual voice before cutting footage, including resumed jobs."""
    wav = ctx.workdir / "narration.wav"
    total = ffprobe_duration(wav)
    target = ctx.target_sec
    if total <= 0 or sum(durs) <= 0:
        raise RuntimeError("Invalid narration duration")
    if target > 0 and abs(total - target) > target * 0.10:
        # Use the runtime tolerance before approaching the hard voice limits.
        ratio = total / target
        tempo = ratio
        if ratio < .80:
            tempo = max(.75, min(.80, ratio / .91))
        elif ratio > 1.25:
            tempo = min(1.33, max(1.25, ratio / 1.09))
        if not .90 <= ratio / tempo <= 1.099:
            raise RuntimeError(f"Narration {total:.1f}s too far from {target:.1f}s for natural pacing")
        tmp = wav.with_name("paced.wav")
        run_command(["ffmpeg", "-y", "-i", str(wav), "-af", f"atempo={tempo:.8f}",
                     "-c:a", "pcm_s16le", str(tmp)], capture=True)
        measured = ffprobe_duration(tmp)
        if abs(measured - target) > target * 0.10:
            raise RuntimeError(f"Adjusted narration {measured:.1f}s outside target {target:.1f}s")
        log.info("Narration %.2fs → %.2fs at %.3fx", total, measured, tempo)
        tmp.replace(wav)
        total = measured
    scale = total / sum(durs)
    adjusted = [float(d) * scale for d in durs]
    ctx.set("section_durs", adjusted)
    ctx.set("narration_duration", total)
    return adjusted


def _credit_start(raw, offset, duration):
    """Require sustained near-black backgrounds with bright lettering in the tail."""
    size = 160 * 90
    cards = []
    for i in range(0, len(raw)-size+1, size):
        frame = raw[i:i+size]
        dark = sum(x < 16 for x in frame) / size
        bright = sum(x > 80 for x in frame) / size
        cards.append(dark >= .68 and .004 <= bright <= .24)
    for j in range(len(cards)-5):
        if cards[j] and sum(cards[j:j+6]) >= 4 and sum(cards[j:]) >= .60*len(cards[j:]):
            return max(0., offset + j*5 - 3)
    return duration


def _story_end(src, ctx):
    duration = ctx.duration
    if duration < 240:
        return duration
    offset = max(duration * .78, duration - 600)
    try:
        proc = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(offset), "-i", str(src),
            "-an", "-vf", "fps=1/5,scale=160:90,format=gray", "-f", "rawvideo", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=180, check=True)
    except subprocess.SubprocessError:
        log.warning("Credit scan unavailable")
        return duration
    end = _credit_start(proc.stdout, offset, duration)
    if end < duration:
        # A long dialogue-free lead-in can contain animated credits as well.
        last = max((float(t["end"]) for t in ctx.get("transcript") or []
                    if t.get("end") and t["end"] <= end and t.get("text","").strip()), default=0)
        if 0 < end-last < 150 and last > duration*.72:
            end = min(end, last+12)
        log.info("Excluding likely credits after %.1fs", end)
    return end


def _story_windows(sections, durs, end):
    """Keep original windows where possible. Divide overlaps by speech duration."""
    needs = [d + 1 for d in durs]
    if sum(needs) > end:
        raise ValueError("Not enough distinct footage before credits")
    remaining, cursor, result = sum(needs), 0., []
    for i, (sec, need) in enumerate(zip(sections, needs)):
        remaining -= need
        left, right = float(sec["movie_start"]), float(sec["movie_end"])
        if i+1 < len(sections):
            following = float(sections[i+1]["movie_start"])
            if following < right:
                right = max(left, following) + (right-max(left, following))*need/(need+needs[i+1])
        hi = min(end-remaining, max(cursor+need, right))
        lo = max(cursor, min(left, hi-need))
        result.append(dict(sec, movie_start=lo, movie_end=hi))
        cursor = hi
    return result


def run(ctx: Context):
    src = ctx.source_path()
    script = ctx.get("script")
    scenes = ctx.get("scenes") or []
    durs = ctx.get("section_durs")
    if not (src and script and durs):
        raise RuntimeError("visuals needs source, script and section_durs")
    if not scenes:
        raise RuntimeError("no scenes — scenes stage must run first")

    if len(durs) != len(script["sections"]):
        raise RuntimeError("Missing section timings")
    action = bool(script.get("action_cut"))
    if not action:
        durs = _fit_narration(ctx, durs)
    audio_end = video_end = 0.0
    duck = not action and ctx.settings.get("duck_original") == "1"
    height = _benchmark_resolution(src, ctx.workdir)
    clips_dir = ctx.workdir / "clips"
    clips_dir.mkdir(exist_ok=True)
    frames_dir = ctx.workdir / "frames"

    sections = script["sections"]
    story_end = ctx.duration if action else _story_end(src, ctx)
    history = []
    if not action and (story_end < ctx.duration or any(
            s["movie_end"]-s["movie_start"] < durs[i]+1 or
            (i and s["movie_start"] < sections[i-1]["movie_end"])
            for i,s in enumerate(sections))):
        try:
            sections = _story_windows(sections, durs, story_end)
        except ValueError:
            # Overlapping model windows: allocate the available story proportionally.
            cursor = 0.
            sections = [dict(sec) for sec in sections]
            for sec, dur in zip(sections, durs):
                sec["movie_start"] = cursor
                cursor += story_end * dur / sum(durs)
                sec["movie_end"] = cursor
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

        audio_end += float(narr_dur)
        remaining = max(0.4, audio_end - video_end)
        if i == len(sections) - 1:
            remaining += 0.1  # final mux trims to the exact narration length
        if action:
            start = sec["center"] - narr_dur/2
            chosen = [({"start": start, "bounds": (ms, me)}, narr_dur)]
        else:
            chosen = _sync_shots(ctx, cands, sec, remaining, story_end)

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
            _cut(src, out, float(s["start"]), take, height, duck, s["bounds"], history)
            sec_clips.append(out)
        if not sec_clips:
            raise RuntimeError(f"no clips produced for section {i + 1}")
        sec_out = ctx.workdir / f"sec_{i:03d}.mp4"
        if action:
            sec_clips[0].replace(sec_out)
        else:
            _concat(sec_clips, sec_out, ctx.workdir)
        for f in sec_clips:
            f.unlink(missing_ok=True)
        section_videos.append(str(sec_out))
        actual = ffprobe_duration(sec_out)
        video_end += actual
        log.info("section %d video %.2fs (narration %.2fs)", i + 1, actual, narr_dur)

    # Save the chosen thumbnail source frame, then drop ALL frames (disk).
    thumb_src = ctx.outdir / "thumb_src.jpg"
    pick = best_frame[1] if best_frame[1] else (
        sorted(scenes, key=lambda s: abs((s["start"] + s["end"]) / 2 - ctx.duration / 2))
        or [{}])[0].get("frame", "")
    if action:
        center = sections[len(sections)//2]["center"]
        run_command(["ffmpeg", "-y", "-ss", str(center), "-i", str(src), "-frames:v", "1",
                     "-vf","scale=1280:-2","-q:v","4",str(thumb_src)],capture=True,check=False)
    elif pick and (frames_dir / pick).exists():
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
