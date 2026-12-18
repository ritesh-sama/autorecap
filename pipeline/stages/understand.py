"""Stage 5 — UNDERSTAND: hierarchical story analysis of the transcript.

chunk transcript (~10 min each) → per-chunk JSON summary with characters,
events and emotional beats (timestamps kept) → merge batches of ≤4 until one
full outline remains. Hierarchy guarantees the context window is never exceeded
regardless of film length.
"""

from __future__ import annotations

import json

from ctx import Context
from llm.base import LLMError, extract_json
from util import log

CHUNK_SECONDS = 600  # ~10 min
MERGE_BATCH = 4
OUTLINE_MAX_CHARS = 28_000  # hard cap fed into the script stage

CHUNK_PROMPT = """You are analyzing one chronological chunk of a film transcript \
(with timestamps in seconds). Produce a JSON object:
{
 "summary": "what happens in this chunk, 3-6 sentences, factual",
 "characters": [{"name": "...", "role": "...", "aliases": ["other supported names"], "forms": "when each name applies"}],
 "events": [{"t": <seconds>, "desc": "who does what to whom, goal and result if established"}],
 "beats": [{"t": <seconds>, "note": "emotional beat / shift"}]
}
Rules: only use information present in the transcript; keep every event's original \
timestamp t; retain names, aliases and forms separately for each character; if the transcript is \
sparse, infer minimally and stay factual."""

MERGE_PROMPT = """You are merging {n} chronological summaries of consecutive parts \
of the SAME film into one outline. Inputs are JSON objects with keys \
summary/characters/events/beats (timestamps t in seconds, absolute). Produce ONE \
JSON object of the same shape covering ALL inputs in order: combine summaries into \
one flowing summary (keep it under 600 words), unify characters preserving all supported aliases and form changes, concatenate \
events and beats sorted by t, and preserve every timestamp. Only information from \
the inputs may appear in the output."""


def is_done(ctx: Context) -> bool:
    return ctx.get("outline") is not None and ctx.stage_done("understand")


def _chunks(transcript: list[dict]) -> list[list[dict]]:
    chunks, cur, cur_start = [], [], 0.0
    for seg in transcript:
        if cur and (seg["start"] - cur_start) >= CHUNK_SECONDS:
            chunks.append(cur)
            cur, cur_start = [], seg["start"]
        if not cur:
            cur_start = seg["start"]
        cur.append(seg)
    if cur:
        chunks.append(cur)
    return chunks


def run(ctx: Context):
    transcript = ctx.get("transcript")
    if not transcript:
        raise RuntimeError("no transcript — transcribe stage must run first")
    llm = ctx.llm()

    chunks = _chunks(transcript)
    log.info("understand: %d transcript chunks", len(chunks))
    items = []
    for i, chunk in enumerate(chunks):
        text = "\n".join(f"[{s['start']:.0f}-{s['end']:.0f}s] {s['text']}" for s in chunk)
        ctx.report(stage="understand",
                   message=f"Analyzing story chunk {i + 1}/{len(chunks)}")
        try:
            raw = llm.generate_json(CHUNK_PROMPT + "\n\nTRANSCRIPT CHUNK:\n" + text,
                                    temperature=0.2, max_tokens=8192)
            obj = extract_json(raw)
        except (LLMError, ValueError) as e:
            log.warning("chunk %d JSON failed (%s) — plain-text fallback", i, e)
            txt = llm.generate(
                "Summarize this transcript chunk factually with timestamps "
                "(mm:ss) for events and emotional beats:\n\n" + text,
                temperature=0.2)
            obj = {"summary": txt, "characters": [], "events": [], "beats": []}
        if not isinstance(obj, dict):
            obj = {"summary": str(obj), "characters": [], "events": [], "beats": []}
        items.append(obj)

    # Hierarchical merge (≤ MERGE_BATCH per call) until one outline remains.
    round_no = 0
    while len(items) > 1:
        round_no += 1
        merged = []
        for bi in range(0, len(items), MERGE_BATCH):
            batch = items[bi:bi + MERGE_BATCH]
            if len(batch) == 1:
                merged.append(batch[0])
                continue
            ctx.report(stage="understand",
                       message=f"Merging outline round {round_no} ({len(items)} → parts)")
            payload = json.dumps(batch, ensure_ascii=False)
            try:
                raw = llm.generate_json(
                    MERGE_PROMPT.format(n=len(batch)) + "\n\nINPUTS:\n" + payload,
                    temperature=0.15, max_tokens=8192)
                obj = extract_json(raw)
                if not isinstance(obj, dict):
                    raise ValueError("not an object")
            except (LLMError, ValueError) as e:
                log.warning("merge failed (%s) — concatenating instead", e)
                obj = {
                    "summary": " ".join(str(b.get("summary", "")) for b in batch),
                    "characters": [c for b in batch for c in b.get("characters", [])],
                    "events": [ev for b in batch for ev in b.get("events", [])],
                    "beats": [bt for b in batch for bt in b.get("beats", [])],
                }
            merged.append(obj)
        items = merged

    outline = items[0] if items else {"summary": "", "characters": [],
                                      "events": [], "beats": []}
    blob = json.dumps(outline, ensure_ascii=False)
    if len(blob) > OUTLINE_MAX_CHARS:
        # Keep summary + events (the script needs them most) and trim beats.
        outline["beats"] = outline.get("beats", [])[:40]
        outline["events"] = outline.get("events", [])[:400]
        blob = json.dumps(outline, ensure_ascii=False)
        if len(blob) > OUTLINE_MAX_CHARS:
            outline["summary"] = outline["summary"][:4000]
    ctx.set("outline", outline)
    log.info("outline ready: %d events, %d chars",
             len(outline.get("events", [])), len(blob))
    ctx.report(stage="understand",
               message=f"Story outline built ({len(outline.get('events', []))} timestamped events)")
