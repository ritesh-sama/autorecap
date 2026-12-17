"""Stage 11 — UPLOAD: YouTube Data API v3 resumable upload + thumbnail.

• access token comes from the Worker (/internal/google-token) — the refresh
  token never leaves Cloudflare and never touches GitHub logs.
• privacy honored from settings (default private — unaudited API projects are
  restricted to private by YouTube; see README for the free audit process).
• status.containsSyntheticMedia = true (AI narration disclosure), with a
  videos.update follow-up because insert alone sometimes doesn't stick.
• quota errors (uploadLimitExceeded / dailyLimitExceeded / quotaExceeded) →
  QuotaError → pipeline reports upload_failed_quota, retried next day.

Also hosts review mode: review_publish() uploads the finished video + thumbnail
to the Drive "Recaps" folder and stops at status=awaiting_review.
"""

from __future__ import annotations

import time
from pathlib import Path

import requests

from ctx import Context
from util import ffprobe_size, log

YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
YT_API = "https://www.googleapis.com/youtube/v3"
CHUNK = 8 * 1024 * 1024
QUOTA_REASONS = ("uploadLimitExceeded", "quotaExceeded", "dailyLimitExceeded",
                 "youtubeSignupRequired")


class QuotaError(RuntimeError):
    """YouTube upload quota exhausted — job → upload_failed_quota."""


def _token(ctx: Context) -> str:
    return ctx.client.google_token()


def is_done(ctx: Context) -> bool:
    return bool(ctx.get("youtube_url")) and ctx.stage_done("upload")


def _metadata(ctx: Context) -> dict:
    meta = ctx.get("metadata")
    if not meta:
        job_meta = {k: ctx.job.get(k) for k in ("title", "description", "tags")}
        if job_meta["title"]:
            meta = {"title": job_meta["title"],
                    "description": job_meta["description"] or "",
                    "tags": job_meta["tags"] or []}
            if isinstance(meta["tags"], str):
                import json
                try:
                    meta["tags"] = json.loads(meta["tags"])
                except ValueError:
                    meta["tags"] = []
    if not meta:
        raise RuntimeError("no metadata available for upload")
    return meta


def _ensure_local_video(ctx: Context) -> Path:
    final = ctx.outdir / "final.mp4"
    if final.exists():
        return final
    # Review-approval resume: pull the video back from Drive.
    fid = ctx.job.get("drive_recap_file_id")
    if not fid:
        raise RuntimeError("final.mp4 missing and no Drive recap file recorded")
    log.info("downloading recap video from Drive (%s)", fid)
    ctx.report(stage="upload", message="Downloading finished video from Drive")
    ctx.drive().download(fid, final)
    return final


def _ensure_local_thumb(ctx: Context) -> Path | None:
    thumb = ctx.outdir / "thumbnail.jpg"
    if thumb.exists():
        return thumb
    fid = ctx.job.get("drive_thumb_file_id")
    if fid:
        try:
            ctx.drive().download(fid, thumb)
            return thumb
        except Exception as e:  # noqa: BLE001
            log.warning("thumbnail download failed: %s", e)
    return None


def _resumable_insert(ctx: Context, meta: dict, video_path: Path) -> str:
    token = _token(ctx)
    size = ffprobe_size(video_path)
    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": (meta.get("description") or "")[:4900],
            "tags": [str(t)[:30] for t in (meta.get("tags") or [])][:15],
            "categoryId": "1",  # Film & Animation
        },
        "status": {
            "privacyStatus": ctx.settings.get("privacy", "private"),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }
    headers = {
        "authorization": f"Bearer {token}",
        "content-type": "application/json; charset=UTF-8",
        "x-upload-content-type": "video/mp4",
        "x-upload-content-length": str(size),
    }
    res = requests.post(
        f"{YT_UPLOAD}?uploadType=resumable&part=snippet,status",
        json=body, headers=headers, timeout=60,
    )
    if res.status_code >= 400:
        text = res.text
        if "containsSyntheticMedia" in text or "unexpected" in text.lower():
            # older API surface without the A/S disclosure field
            body["status"].pop("containsSyntheticMedia", None)
            res = requests.post(
                f"{YT_UPLOAD}?uploadType=resumable&part=snippet,status",
                json=body, headers=headers, timeout=60,
            )
        if res.status_code >= 400:
            if any(r in text for r in QUOTA_REASONS):
                raise QuotaError(f"YouTube refused upload: {text[:300]}")
            raise RuntimeError(f"resumable init failed {res.status_code}: {text[:400]}")
    session = res.headers["location"]

    offset = 0
    with open(video_path, "rb") as fh:
        while offset < size:
            fh.seek(offset)
            chunk = fh.read(CHUNK)
            end = offset + len(chunk) - 1
            put_headers = {
                "authorization": f"Bearer {token}",
                "content-range": f"bytes {offset}-{end}/{size}",
                "content-type": "video/mp4",
                "content-length": str(len(chunk)),
            }
            for attempt in range(6):
                put = requests.put(session, data=chunk, headers=put_headers,
                                   timeout=600)
                if put.status_code in (200, 201):
                    data = put.json()
                    vid = data.get("id")
                    if not vid:
                        raise RuntimeError(f"upload response missing id: {data}")
                    return vid
                if put.status_code in (308, 429, 500, 502, 503):
                    time.sleep(min(60, 2 ** attempt * 3))
                    continue
                if any(r in put.text for r in QUOTA_REASONS):
                    raise QuotaError(f"YouTube chunk rejected: {put.text[:300]}")
                raise RuntimeError(f"upload chunk failed {put.status_code}: {put.text[:300]}")
            raise RuntimeError("upload retry budget exhausted")
    raise RuntimeError("upload did not complete")


def _set_thumbnail(ctx: Context, video_id: str, thumb: Path):
    token = _token(ctx)
    boundary = f"thumb_{int(time.time())}"
    meta_json = '{"snippet":{}}'
    data = thumb.read_bytes()
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{meta_json}\r\n"
        f"--{boundary}\r\nContent-Type: image/jpeg\r\n\r\n"
    ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
    last = None
    for attempt in range(4):
        res = requests.post(
            f"{YT_API}/thumbnails/set",
            params={"videoId": video_id},
            data=body,
            headers={"authorization": f"Bearer {token}",
                     "content-type": f"multipart/related; boundary={boundary}"},
            timeout=60,
        )
        if res.status_code == 204:
            return
        last = f"{res.status_code}: {res.text[:200]}"
        # 409 ABORTED right after insert is common → backoff retry
        time.sleep(2 ** attempt * 2)
    log.warning("thumbnail set failed (non-fatal): %s", last)


def _reinforce_synthetic_flag(ctx: Context, video_id: str, meta: dict):
    """insert sometimes doesn't stick the A/S flag → follow-up videos.update."""
    token = _token(ctx)
    privacy = ctx.settings.get("privacy", "private")
    body = {
        "id": video_id,
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
            "license": "youtube",
            "containsSyntheticMedia": True,
        },
    }
    for attempt in range(3):
        res = requests.put(
            f"{YT_API}/videos",
            params={"part": "status"},
            json=body,
            headers={"authorization": f"Bearer {token}",
                     "content-type": "application/json"},
            timeout=60,
        )
        if res.status_code in (200, 204):
            return
        if res.status_code in (409, 500, 503):
            time.sleep(2 ** attempt * 3)
            continue
        log.warning("videos.update synthetic flag failed: %s %s",
                    res.status_code, res.text[:200])
        return
    log.warning("videos.update synthetic flag gave up after retries")


def run(ctx: Context):
    meta = _metadata(ctx)
    video_path = _ensure_local_video(ctx)
    thumb = _ensure_local_thumb(ctx)

    ctx.report(stage="upload",
               message=f"Uploading to YouTube ({video_path.stat().st_size / 1e6:.0f} MB, "
                       f"privacy={ctx.settings.get('privacy', 'private')})")
    video_id = _resumable_insert(ctx, meta, video_path)
    url = f"https://www.youtube.com/watch?v={video_id}"
    log.info("uploaded: %s", url)

    if thumb:
        _set_thumbnail(ctx, video_id, thumb)
    _reinforce_synthetic_flag(ctx, video_id, meta)

    ctx.set("youtube_url", url)
    ctx.report(
        status="completed",
        stage="upload",
        progress=100,
        message="Uploaded to YouTube",
        result={
            "youtube_url": url,
            "title": meta["title"],
            "description": meta.get("description"),
            "tags": meta.get("tags") or [],
        },
    )


def review_publish(ctx: Context):
    """Review mode: park the finished video + thumbnail in Drive, stop the job
    at awaiting_review (the dashboard's Approve dispatches stage=upload)."""
    import json as _json
    video_path = _ensure_local_video(ctx)
    thumb = _ensure_local_thumb(ctx)
    meta = _metadata(ctx)

    drive = ctx.drive()
    folder_id = ctx.settings.get("recap_folder_id") or drive.ensure_folder("AutoRecaps")
    ctx.report(stage="metadata", message="Review mode: saving video to Drive")

    vid_name = f"autorecap-{ctx.cfg.job_id}.mp4"
    video_fid = drive.upload_file(folder_id, vid_name, video_path, "video/mp4")
    thumb_fid = None
    if thumb:
        try:
            thumb_fid = drive.upload_small(folder_id,
                                           f"autorecap-{ctx.cfg.job_id}-thumb.jpg",
                                           thumb.read_bytes(), "image/jpeg")
        except Exception as e:  # noqa: BLE001 — thumbnail is optional
            log.warning("thumb upload failed: %s", e)

    # Bundle metadata + script so the upload-only run has everything.
    ctx.upload_bundle({"metadata": meta})

    script = ctx.get("script")
    ctx.report(
        status="awaiting_review",
        stage="metadata",
        progress=94,
        message="Awaiting review — approve in the dashboard to upload to YouTube",
        result={
            "drive_recap_file_id": video_fid,
            "drive_recap_url": f"https://drive.google.com/file/d/{video_fid}/view",
            "drive_thumb_file_id": thumb_fid,
            "title": meta["title"],
            "description": meta.get("description"),
            "tags": meta.get("tags") or [],
            "script": script,
        },
    )
    log.info("review publish done → %s", video_fid)
