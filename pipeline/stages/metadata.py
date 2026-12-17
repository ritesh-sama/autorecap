"""Stage 10 — METADATA: Gemini title (<70 chars, minimal spoilers), description
(hook + spoiler warning + chapter timestamps + AI-voice disclosure — the last
three are template-guaranteed), 10–15 tags; Pillow thumbnail from the strongest
frame with a text overlay.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from ctx import Context
from llm.base import LLMError, extract_json
from util import fmt_ts, log, save_json, word_count

AI_DISCLOSURE = (
    "🎙️ AI disclosure: the narration in this video is AI-generated "
    "(Kyutai Pocket TTS) and the recap was produced automatically by AutoRecap."
)
SPOILER_WARNING = "⚠️ Spoilers — this recap covers the entire story."

PROMPT = """Create YouTube metadata for an automatic recap video of a film/episode.

STORY SUMMARY (factual, from analysis):
{summary}

RECAP STRUCTURE: {n_sections} narrated sections, total {words} words.
Return strict JSON:
{{
 "title": "<max 68 characters, intriguing but almost no plot spoilers — a hook + the title>",
 "hook": "<1-2 sentence description for the description box, mild spoilers OK, no ending reveal>",
 "tags": ["10 to 15 lowercase search tags"]
}}
Title must include the film/episode name if it appears in the summary. No emoji in title."""


def is_done(ctx: Context) -> bool:
    return ctx.get("metadata") is not None and ctx.stage_done("metadata")


def _trim_title(title: str) -> str:
    title = " ".join(title.split())
    if len(title) <= 70:
        return title
    cut = title[:67].rsplit(" ", 1)[0]
    return cut + "…"


def run(ctx: Context):
    outline = ctx.get("outline") or {}
    script = ctx.get("script")
    durs = ctx.get("section_durs")
    if not script:
        raise RuntimeError("no script — script stage must run first")
    llm = ctx.llm()

    summary = str(outline.get("summary", ""))[:6000]
    ctx.report(stage="metadata", message="Generating title, description and tags")
    raw = ""
    for attempt in (1, 2):
        prompt = PROMPT.format(summary=summary or json.dumps(outline)[:4000],
                               n_sections=len(script["sections"]),
                               words=script.get("word_count", word_count(
                                   " ".join(s["text"] for s in script["sections"]))))
        if attempt == 2:
            prompt += "\nYour previous title was too long (>70 chars). Shorten it."
        try:
            raw = llm.generate_json(prompt, temperature=0.5, max_tokens=4096)
            obj = extract_json(raw)
            if isinstance(obj, dict) and obj.get("title") and obj.get("hook"):
                break
        except (LLMError, ValueError) as e:
            log.warning("metadata attempt %d failed: %s", attempt, e)
            obj = None
    if not isinstance(obj, dict) or not obj.get("title"):
        raise RuntimeError("metadata generation failed: no usable title")

    title = _trim_title(str(obj["title"]))[:100]
    hook = " ".join(str(obj.get("hook", "")).split())[:900]
    tags = []
    for t in obj.get("tags", []):
        t = str(t).strip().lower()[:30]
        if t and t not in tags:
            tags.append(t)
    # pad/trim to 10–15 tags
    if len(tags) < 10:
        for extra in ["movie recap", "film summary", "recap", "plot explained",
                      "full story", "movie summary", "ending explained"]:
            if extra not in tags:
                tags.append(extra)
            if len(tags) >= 10:
                break
    tags = tags[:15]

    # Chapter timestamps = cumulative narration time of each section.
    chapters = ["00:00 Intro"]
    t = 0.0
    if durs:
        for i, d in enumerate(durs[1:], start=1):
            t += float(d)
            label = script["sections"][i].get("label") or f"Part {i + 1}"
            chapters.append(f"{fmt_ts(t)} {label}")
    description = (
        f"{hook}\n\n"
        f"{SPOILER_WARNING}\n\n"
        "Chapters:\n" + "\n".join(chapters) + "\n\n"
        f"{AI_DISCLOSURE}"
    )

    # ── thumbnail ──
    thumb_out = ctx.outdir / "thumbnail.jpg"
    _make_thumbnail(ctx, title, thumb_out)

    meta = {"title": title, "description": description, "tags": tags,
            "chapters": chapters}
    ctx.set("metadata", meta)
    save_json(ctx.outdir / "metadata.json", meta)
    save_json(ctx.outdir / "script.json", script)
    log.info("metadata: %r (%d tags)", title, len(tags))
    ctx.report(stage="metadata", message=f"Metadata ready: “{title}”")


def _make_thumbnail(ctx: Context, title: str, out: Path):
    from PIL import Image, ImageDraw, ImageFont  # deferred

    src = ctx.outdir / "thumb_src.jpg"
    img = Image.open(src).convert("RGB") if src.exists() else None
    W, H = 1280, 720
    if img is None:
        img = Image.new("RGB", (W, H), (16, 20, 28))
    # cover-crop to 16:9
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale), int(img.height * scale)),
                     Image.LANCZOS)
    left = (img.width - W) // 2
    top = (img.height - H) // 2
    img = img.crop((left, top, left + W, top + H))

    # bottom gradient panel
    overlay = Image.new("L", (1, H), 0)
    for y in range(H):
        overlay.putpixel((0, y), 0 if y < int(H * 0.45)
                         else int((y - H * 0.45) / (H * 0.55) * 215))
    mask = overlay.resize((W, H))
    black = Image.new("RGB", (W, H), (0, 0, 0))
    img = Image.composite(black, img, mask)

    draw = ImageDraw.Draw(img)
    font = _font(58)
    small = _font(26)
    lines = textwrap.wrap(title, width=26)[:3]
    y = H - 40 - len(lines) * 64
    for line in lines:
        draw.text((48, y), line, font=font, fill=(255, 255, 255),
                  stroke_width=3, stroke_fill=(0, 0, 0))
        y += 64
    draw.text((48, H - 44), "AI-NARRATED RECAP", font=small,
              fill=(120, 190, 255), stroke_width=2, stroke_fill=(0, 0, 0))
    img.save(out, "JPEG", quality=88, optimize=True)


def _font(size: int):
    from PIL import ImageFont
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf"):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()
