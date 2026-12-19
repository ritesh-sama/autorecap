"""Reuse successful analysis replies across retries of the same job."""
import hashlib
import json

from gdrive import UPLOAD, WORK_FOLDER_NAME
from util import log, strip_code_fences


class AnalysisCache:
    def __init__(self, ctx):
        self.ctx = ctx
        self.name = f"autorecap-analysis-{ctx.cfg.job_id}.json"
        self.entries = {}
        self.pending = 0
        self.folder = self.file = None
        try:
            drive = ctx.drive()
            folder = drive.ensure_folder(WORK_FOLDER_NAME)
            matches = [f for f in drive.list_folder(folder)
                       if f["name"] == self.name and f.get("isAppAuthorized")
                       and f["mimeType"] == "application/json"]
            if matches:
                item = max(matches, key=lambda f: f["modifiedTime"])
                if int(item.get("size", 0)) > 4000000:
                    return
                path = ctx.workdir / "analysis.json"
                drive.download(item["id"], path)
                data = json.loads(path.read_bytes())
                if (data.get("source") != ctx.cfg.file_id or data.get("job") != ctx.cfg.job_id
                        or not isinstance(data.get("entries"), dict)):
                    return
                self.entries = data["entries"]
                self.file = item["id"]
                log.info("Loaded %d prior analysis responses", len(self.entries))
            self.folder = folder
        except Exception as exc:
            log.warning("Analysis cache unavailable: %s", type(exc).__name__)

    @staticmethod
    def key(model, body):
        # Includes prompt, settings, and actual image bytes. Never persist request data.
        return hashlib.sha256(json.dumps([model, body], sort_keys=True).encode()).hexdigest()

    def remember(self, key, reply):
        if not self.folder:
            return
        try:
            data = json.loads(strip_code_fences(reply))
        except ValueError:
            return
        if not isinstance(data, (dict, list)) or not data:
            return
        self.entries[key] = reply
        self.pending += 1
        if self.pending >= 5:
            self.flush()

    def flush(self):
        if not self.pending or not self.folder:
            return
        try:
            blob = json.dumps(dict(job=self.ctx.cfg.job_id, source=self.ctx.cfg.file_id,
                                   entries=self.entries)).encode()
            if len(blob) > 4000000:
                raise ValueError("Analysis cache size limit")
            drive = self.ctx.drive()
            if self.file:
                drive._request("PATCH", f"{UPLOAD}/files/{self.file}",
                               params={"uploadType": "media"}, data=blob,
                               headers={"content-type": "application/json"}).raise_for_status()
            else:
                self.file = drive.upload_small(self.folder, self.name, blob, "application/json")
            self.pending = 0
        except Exception as exc:
            self.folder = None
            log.warning("Disabled analysis checkpoint writes: %s", type(exc).__name__)
