"""Recover legacy missed dispatches and trash only old app intermediates."""
import os
import re
from datetime import datetime, timedelta, timezone

from config import STAGE_PROGRESS
from gdrive import Drive, DRIVE, WORK_FOLDER_NAME
from status import WorkerClient

UUID = r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})"
DAY = timedelta(days=1)


def identify(item):
    if item.get("isAppAuthorized") is not True:
        return
    for pattern, mime in [(r"autorecap-(?:work|analysis)-" + UUID + r"\.json", "application/json"),
                          (r"autorecap-narr-" + UUID + r"\.wav", "audio/wav")]:
        match = re.fullmatch(pattern, item["name"])
        if match and item["mimeType"] == mime:
            return match[1]


def age(timestamp):
    return datetime.now(timezone.utc) - datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def maintain(client, drive, items, clean):
    job = client.get_config()["job"]
    if job["id"] != client.job_id:
        return
    stage = job.get("stage")
    if (job["status"] == "running" and stage in ("tts", "visuals")
            and (job.get("message") or "").startswith("Chaining run:")
            and age(job["updated_at"]) > timedelta(minutes=15)
            and any(i["name"] == f"autorecap-work-{client.job_id}.json" for i in items)):
        client.dispatch_next(stage, STAGE_PROGRESS[stage], "Recovering missed handoff")
        print("Requested continuation at", stage)
        return
    if not clean or job["status"] not in ("completed", "cancelled", "failed"):
        return
    # Preserve failed jobs for a week for manual retries.
    retention = 7 * DAY if job["status"] == "failed" else DAY
    if not job.get("finished_at") or age(job["finished_at"]) < retention:
        return
    for item in items:
        if item["id"] in (job["file_id"], job.get("drive_recap_file_id"), job.get("drive_thumb_file_id")):
            continue
        if age(item["modifiedTime"]) < retention:
            continue
        if client.get_config()["job"] != job:
            return
        drive._request("PATCH", f"{DRIVE}/files/{item['id']}",
                       json={"trashed": True}).raise_for_status()
        print("Moved temporary file to Trash")


def main():
    url, key = os.environ["WORKER_URL"], os.environ["PIPELINE_SECRET"]
    drive = Drive(WorkerClient(url, key, "maintenance"))
    groups = {}
    for item in drive.list_folder(drive.ensure_folder(WORK_FOLDER_NAME)):
        jid = identify(item)
        if jid:
            groups.setdefault(jid, []).append(item)
    failures = 0
    for jid, items in groups.items():
        try:
            maintain(WorkerClient(url, key, jid), drive, items,
                     clean=os.getenv("GITHUB_EVENT_NAME") != "push")
        except Exception as exc:
            print("Skipped group:", type(exc).__name__)
            failures += 1
    print("Checked job groups:", len(groups))
    if failures:
        raise SystemExit(f"Could not maintain {failures} job groups")


if __name__ == "__main__":
    main()
