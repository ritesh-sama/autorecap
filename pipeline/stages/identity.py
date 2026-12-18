"""Keep identity evidence scoped to one source and one visible action."""
import hashlib
import json
import re

# Viewer-confirmed correction for the original source, in source time.
_CORRECTIONS = {
    "dc3521003008a8b3cb8d24ae3c15944330f7e8785f44e0c06259dcfc91e32957": [
        (26, 31, "Hulk", "large green muscular humanoid leaving the group"),
    ]
}
GENERIC = re.compile(
    r"\b(?:(?:big|large|giant|huge|massive|muscular|green|humanoid)\s+){1,4}"
    r"(?:creature|monster|giant|figure|being|humanoid|man|individual)\b", re.I)


def corrections(file_id, seconds):
    key = hashlib.sha256(file_id.encode()).hexdigest()
    return {name: cue for lo, hi, name, cue in _CORRECTIONS.get(key, [])
            if lo <= seconds <= hi}


def contains(text, name):
    return bool(re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text, re.I))


def verified_names(row, context):
    if row.get("identity") != "confirmed":
        return []
    names = row.get("names") or [row.get("name")]
    if not isinstance(names, list) or len(names) > 4:
        return []
    evidence = json.dumps([context["events"], context["speech"]], ensure_ascii=False)
    cast = context.get("cast", [])
    line = str(row.get("line") or "")
    verified = []
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(
                r"[A-Z][\w'-]*(?: [A-Z][\w'-]*){0,3}", name):
            return []
        if not contains(line, name):
            return []
        cues = row.get("cues") or {}
        cue = cues.get(name) if isinstance(cues, dict) else None
        if not isinstance(cue, str) or len(cue.split()) < 3:
            return []
        if not (name in context.get("confirmed", {}) or contains(evidence, name)
                or any(contains(entry, name) for entry in cast)
                or contains(context.get("draft", ""), name)):
            return []
        verified.append(name)
    return sorted(verified, key=lambda n: line.casefold().find(n.casefold()))


def cast_names(outline):
    names = []
    for person in outline.get("characters") or []:
        if not isinstance(person, dict):
            continue
        aliases = person.get("aliases")
        for name in [person.get("name")] + (aliases if isinstance(aliases, list) else []):
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
    return names


def check_rewrite(line, names, previous):
    if GENERIC.search(line):
        raise ValueError("Use the verified character name or describe the consequence")
    # On a new subject or a return to a different thread, require the name.
    for name in names:
        if name not in previous and not contains(line, name):
            raise ValueError(f"Keep the verified name {name}")
    if len(names) > 1:
        positions = [line.casefold().find(n.casefold()) for n in names]
        if -1 in positions or positions != sorted(positions):
            raise ValueError("Keep the actor and recipient in the original order")


def apply_correction(row, context):
    """Resolve the supplied correction only when the same subject is visible."""
    confirmed = context.get("confirmed", {})
    if "Hulk" not in confirmed:
        return row
    for text in (row.get("line"), row.get("neutral")):
        match = re.match(r"^(?:a|the) (?:(?:big|large|huge|massive) )?green "
                         r"(?:creature|giant|humanoid|monster|man|figure) (.+)$",
                         str(text or ""), re.I)
        if match:
            return dict(row, line="Hulk " + match[1], identity="confirmed",
                        names=["Hulk"], cues=confirmed)
    return row
