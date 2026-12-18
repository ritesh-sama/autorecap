"""Choose the most important visible actions and keep each line with its source."""
import re
from PIL import Image
import numpy as np
from ctx import Context
from util import log, word_count

_REJECT = re.compile(
    r"""["“”‘«»?!:;]|(?:^|\s)'|'(?:\s|$)|\b(?:says?|said|tells?|asks?|replies|shouts?|"""
    r"""whispers?|explains?|declares?|quotes?|dialogue|conversation|speaks?|talks?|"""
    r"""realizes?|knows?|feels?|thinks?|believes?|wants?|hopes?|symbolizes?|suggests?|"""
    r"""destiny|lesson|tension|suspense|foreshadows?|reminds us|we see|you|viewer|"""
    r"""scene|camera|screen|shot|credits?|logo|title card|subtitles?|narrator|"""
    r"""in the end|little does|what happens|only time|stay tuned|this shows)\b""", re.I)


def _line(text):
    text = " ".join(str(text or "").split()).rstrip(".")
    if _REJECT.search(text) or ". " in text or not 5 <= word_count(text) <= 12:
        return ""
    return text + "."


def is_done(ctx: Context) -> bool:
    return bool((ctx.get("script") or {}).get("action_cut")) and ctx.stage_done("script")


def run(ctx: Context):
    ctx.report(stage="script", message="Selecting visible actions and matching narration")
    count = max(1, round(ctx.target_sec / 3.5))
    candidates = []
    signatures = {}
    for sc in ctx.get("scenes") or []:
        mid = (sc["start"] + sc["end"]) / 2
        line = _line(sc.get("caption"))
        score = sc.get("importance", 0)
        if not line or score < 2 or mid < 2 or mid+2 > ctx.duration:
            continue
        terms = set(re.findall(r"[a-z]{3,}", line.lower())) - {"the","and","with","his","her"}
        frame = ctx.workdir / "frames" / sc["frame"]
        if frame.exists():
            with Image.open(frame) as im:
                sample = np.asarray(im.convert("L").resize((72, 16)), dtype=np.int16)
            if sample.std() < 7:
                continue
            signatures[mid] = sample
        candidates.append((score, min(4, sc["end"]-sc["start"]), mid, line, terms))
    # Give each part of the film a chance, then fill spare slots by importance.
    chosen, buckets = [], set()
    ordered = sorted(candidates, key=lambda x: (-x[0], -x[1], x[2]))
    for spread in (True, False):
        for score, _, mid, line, terms in ordered:
            if len(chosen) >= count:
                break
            bucket = int(mid * count / ctx.duration)
            if spread and bucket in buckets:
                continue
            if any(abs(mid-t) < 4.05 or line.lower() == prev.lower() or
                   len(terms & words) >= .8 * max(1, len(terms | words))
                   for t, prev, words in chosen):
                continue
            if mid in signatures and any(t in signatures and
                    np.abs(signatures[t] - signatures[mid]).mean() < 5 for t, _, _ in chosen):
                continue
            chosen.append((mid,line,terms))
            buckets.add(bucket)
    if not chosen:
        raise RuntimeError("No usable visible actions. Check vision captions and rerun scenes.")
    seconds = max(3., min(4., round(ctx.target_sec * 30 / len(chosen)) / 30))
    sections = [dict(text=line, movie_start=t-2, movie_end=t+2, center=t)
                for t,line,_ in sorted(chosen)]
    ctx.set("script", dict(action_cut=True, sections=sections, shot_sec=seconds,
            word_count=sum(word_count(s["text"]) for s in sections)))
    log.info("Selected %d distinct actions from %d candidates at %.2fs each",
             len(sections), len(candidates), seconds)
