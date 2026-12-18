"""Stage 4 — SCENES: PySceneDetect (content detector on a downscaled copy),
one keyframe per scene (capped at a few hundred), batched Gemini vision captions
with free-tier pacing/backoff (handled inside the provider).
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from ctx import Context
from util import log, run as run_command, save_json

MAX_SCENES = 350          # hard cap — keeps disk + Gemini calls bounded
BATCH = 6                 # images per caption request
FRAME_W = 640             # keyframe width (keeps base64 payloads small)


def is_done(ctx: Context) -> bool:
    return ctx.get("scenes") is not None and ctx.stage_done("scenes")


def _detect(src: Path, workdir: Path, duration: float) -> list[tuple[float, float]]:
    det = workdir / "det.mp4"
    run_command(["ffmpeg", "-y", "-i", str(src), "-vf", "scale=-2:480", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", str(det)])
    scenes: list[tuple[float, float]] = []
    try:
        from scenedetect import open_video, SceneManager
        from scenedetect.detectors import ContentDetector

        video = open_video(str(det))
        sm = SceneManager()
        sm.add_detector(ContentDetector(threshold=27.0))
        sm.detect_scenes(video, show_progress=True)
        for a, b in sm.get_scene_list():
            scenes.append((float(a.get_seconds()), float(b.get_seconds())))
    except Exception as e:  # noqa: BLE001 — fall back to interval slicing
        log.warning("PySceneDetect failed (%s) → interval fallback", e)
        scenes = []
    finally:
        det.unlink(missing_ok=True)

    # Too few cuts (slow drama / animation) → fixed 25 s windows instead.
    if len(scenes) < 3:
        step = 25.0
        scenes = [(t, min(t + step, duration)) for t in
                  [i * step for i in range(int(duration / step) + 1)] if t < duration]
        log.info("interval fallback: %d windows", len(scenes))

    # Cap scene count with an even stride (keeps full-timeline coverage).
    if len(scenes) > MAX_SCENES:
        stride = len(scenes) / MAX_SCENES
        scenes = [scenes[int(i * stride)] for i in range(MAX_SCENES)]
        log.info("capped scenes to %d", len(scenes))
    return scenes


def _extract_frame(src: Path, t: float, out: Path) -> bool:
    proc = run_command(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
                "-vf", f"scale={FRAME_W}:-2", "-q:v", "4", str(out)],
               check=False, capture=True)
    return proc.returncode == 0 and out.exists() and out.stat().st_size > 0


def _parse_captions(text: str, n: int) -> dict[int, str]:
    """Tolerant parser: JSON array preferred, 'N: caption' lines fallback."""
    out: dict[int, str] = {}
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-z]*\n?", "", t)
        t = re.sub(r"\n?```$", "", t)
    try:
        data = json.loads(t)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and "i" in item:
                    out[int(item["i"])] = str(item.get("caption", "")).strip()
            if out:
                return out
    except ValueError:
        pass
    for m in re.finditer(r"(\d+)\s*[:\-]\s*(.+)", t):
        out[int(m.group(1))] = m.group(2).strip()
    return out


def run(ctx: Context):
    src = ctx.source_path()
    duration = ctx.duration
    frames_dir = ctx.workdir / "frames"
    frames_dir.mkdir(exist_ok=True)

    ctx.stage_start("scenes", "Detecting scenes")
    raw = _detect(src, ctx.workdir, duration)
    log.info("detected %d scenes", len(raw))

    ctx.report(stage="scenes", message=f"Extracting keyframes from {len(raw)} scenes")
    kept: list[dict] = []
    for i, (s, e) in enumerate(raw):
        mid = (s + e) / 2.0
        frame = frames_dir / f"f{i:04d}.jpg"
        if _extract_frame(src, mid, frame):
            kept.append({"start": round(s, 2), "end": round(e, 2),
                         "caption": "", "frame": frame.name})
    log.info("extracted %d keyframes", len(kept))
    if not kept:
        raise RuntimeError("no keyframes extracted — cannot caption scenes")

    # Batch caption with Gemini vision.
    llm = ctx.llm()
    prompt = (
        "You are captioning stills from one film, in chronological order. "
        "For EACH image, output a JSON array of objects "
        '[{"i": <index>, "caption": "<one factual sentence>"}] covering: '
        "setting/location, who is visible, what is happening, and mood/lighting. "
        "Be concrete and literal — later stages match narration to these captions, "
        "so never invent plot details that are not visible. Indices must match the "
        "image order within this batch, starting at zero."
    )
    total_batches = (len(kept) + BATCH - 1) // BATCH
    for bi in range(total_batches):
        chunk = kept[bi * BATCH:(bi + 1) * BATCH]
        chunk = [sc for sc in chunk if (frames_dir / sc["frame"]).exists()]
        images = []
        for j, sc in enumerate(chunk):
            fp = frames_dir / sc["frame"]
            if fp.exists():
                images.append((fp.read_bytes(), "image/jpeg"))
        if not images:
            continue
        ctx.report(stage="scenes",
                   message=f"Captioning scenes {bi * BATCH + 1}–{bi * BATCH + len(chunk)} of {len(kept)}")
        local_prompt = prompt + f" Use indices 0 through {len(images)-1}."
        try:
            reply = llm.generate(local_prompt, images=images, json_mode=True,
                                 temperature=0.2, max_tokens=4096)
            caps = _parse_captions(reply, len(chunk))
            for j, sc in enumerate(chunk):
                sc["caption"] = caps.get(j, "")[:400]
        except Exception as e:  # noqa: BLE001 — one retry, then captionless
            log.warning("caption batch %d failed (%s) — retrying once", bi, e)
            try:
                reply = llm.generate(local_prompt, images=images, temperature=0.2,
                                     max_tokens=4096)
                caps = _parse_captions(reply, len(chunk))
                for j, sc in enumerate(chunk):
                    sc["caption"] = caps.get(j, "")[:400]
            except Exception as e2:  # noqa: BLE001
                log.warning("caption batch %d retry failed: %s", bi, e2)

    captioned = sum(1 for s in kept if s["caption"])
    ctx.set("scenes", kept)
    save_json(ctx.workdir / "scenes.json", kept)
    ctx.report(stage="scenes", message=f"{len(kept)} scenes captioned ({captioned} with AI descriptions)")
