"""Stage 1 — DOWNLOAD: stream the source video (and a matching .srt) from Drive."""

from __future__ import annotations

from ctx import Context
from util import log

_LAST = {"t": 0.0, "pct": -1}


def is_done(ctx: Context) -> bool:
    return ctx.source_path() is not None and ctx.stage_done("download")


def run(ctx: Context):
    drive = ctx.drive()
    folder_id = ctx.settings.get("drive_folder_id", "")

    meta = drive.get(ctx.cfg.file_id)
    name = meta.get("name", "source.mp4")
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ".mp4"
    dest = ctx.workdir / f"source{ext}"
    size = int(meta.get("size") or 0)

    def cb(done: int, total: int):
        import time
        now = time.time()
        pct = int(done * 100 / total)
        if now - _LAST["t"] > 15 and pct != _LAST["pct"]:
            _LAST["t"], _LAST["pct"] = now, pct
            ctx.report(stage="download",
                       message=f"Downloading {name} — {pct}% ({done // 1_000_000}/{total // 1_000_000} MB)")

    log.info("downloading %s (%.1f MB)", name, size / 1e6 if size else -1)
    ctx.report(stage="download", message=f"Downloading {name}")
    drive.download(ctx.cfg.file_id, dest, progress_cb=cb)
    ctx.set("source_name", name)
    log.info("source saved: %s (%.1f MB)", dest, dest.stat().st_size / 1e6)

    # Matching subtitles: <stem>.srt next to the video in the same folder.
    if folder_id:
        stem = name.rsplit(".", 1)[0]
        srt_meta = drive.find_srt(folder_id, stem)
        if srt_meta:
            log.info("found subtitles: %s", srt_meta["name"])
            drive.download(srt_meta["id"], ctx.workdir / "source.srt")
            ctx.report(stage="download", message="Downloaded source + subtitles")
