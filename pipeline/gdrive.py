"""Google Drive REST helpers (uses the short-lived access token from the Worker).

Folders used by the system:
  • source folder   — user-configured; scheduler lists videos from here
  • "AutoRecap Work"— app-created; intermediate bundles + narration wav
  • recap folder    — user-configured or app-created "AutoRecaps" (review mode)
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import requests

from status import WorkerClient

DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
WORK_FOLDER_NAME = "AutoRecap Work"
RECAP_FOLDER_NAME = "AutoRecaps"
MULTIPART_LIMIT = 4 * 1024 * 1024  # below → multipart, above → resumable
CHUNK = 8 * 1024 * 1024


class Drive:
    def __init__(self, client: WorkerClient):
        self.client = client
        self._token: str | None = None

    @property
    def token(self) -> str:
        if not self._token:
            self._token = self.client.google_token()
        return self._token

    def _headers(self) -> dict:
        return {"authorization": f"Bearer {self.token}"}

    def _request(self, method: str, url: str, **kw) -> requests.Response:
        headers = kw.pop("headers", {})
        res = requests.request(method, url, headers={**headers, **self._headers()}, timeout=300, **kw)
        if res.status_code == 401:
            # Token expired mid-run → fetch a fresh one and retry once.
            self._token = self.client.google_token()
            res = requests.request(method, url, headers={**headers, **self._headers()}, timeout=300, **kw)
        return res

    # ── metadata ─────────────────────────────────────────────────────────
    def get(self, file_id: str) -> dict:
        res = self._request(
            "GET",
            f"{DRIVE}/files/{file_id}",
            params={"fields": "id,name,mimeType,size,createdTime",
                    "supportsAllDrives": "true"},
        )
        res.raise_for_status()
        return res.json()

    def list_folder(self, folder_id: str) -> list[dict]:
        out, page = [], None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,createdTime,isAppAuthorized)",
                "pageSize": 1000,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page:
                params["pageToken"] = page
            res = self._request("GET", f"{DRIVE}/files", params=params)
            res.raise_for_status()
            data = res.json()
            out.extend(data.get("files", []))
            page = data.get("nextPageToken")
            if not page:
                return out

    def find_srt(self, folder_id: str, stem: str) -> dict | None:
        want = (stem + ".srt").lower()
        for f in self.list_folder(folder_id):
            if f["name"].lower() == want and f["mimeType"] == "text/plain":
                return f
            # some providers store .srt as application/x-subrip
            if f["name"].lower() == want and f["name"].lower().endswith(".srt"):
                return f
        return None

    def ensure_folder(self, name: str) -> str:
        """Find (or create) an app-owned folder in My Drive root."""
        q = (f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' "
             f"and trashed = false and 'root' in parents")
        res = self._request(
            "GET", f"{DRIVE}/files",
            params={"q": q, "fields": "files(id,name)", "pageSize": 1,
                    "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"},
        )
        res.raise_for_status()
        files = res.json().get("files", [])
        if files:
            return files[0]["id"]
        res = self._request(
            "POST", f"{DRIVE}/files",
            params={"fields": "id"},
            json={"name": name, "mimeType": "application/vnd.google-apps.folder"},
        )
        res.raise_for_status()
        return res.json()["id"]

    # ── download ─────────────────────────────────────────────────────────
    def download(self, file_id: str, dest: Path, progress_cb=None) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        res = self._request(
            "GET", f"{DRIVE}/files/{file_id}",
            params={"alt": "media", "supportsAllDrives": "true"},
            stream=True,
        )
        res.raise_for_status()
        total = int(res.headers.get("content-length") or 0)
        done = 0
        with open(dest, "wb") as fh:
            for chunk in res.iter_content(chunk_size=1 << 20):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                if progress_cb and total:
                    progress_cb(done, total)
        return dest

    # ── upload ───────────────────────────────────────────────────────────
    def upload_small(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Multipart upload for files < ~4 MB (json, srt, thumbnail)."""
        boundary = f"autorecap_{int(time.time()*1000)}"
        meta = {"name": name, "parents": [folder_id]}
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n"
        ).encode() + data + f"\r\n--{boundary}--\r\n".encode()
        res = self._request(
            "POST", f"{UPLOAD}/files",
            params={"uploadType": "multipart", "fields": "id,name",
                    "supportsAllDrives": "true"},
            data=body,
            headers={"content-type": f"multipart/related; boundary={boundary}"},
        )
        res.raise_for_status()
        return res.json()["id"]

    def upload_file(self, folder_id: str, name: str, path: Path, mime: str,
                    progress_cb=None) -> str:
        """Resumable upload for large files (recap video, narration wav)."""
        size = path.stat().st_size
        if size <= MULTIPART_LIMIT:
            return self.upload_small(folder_id, name, path.read_bytes(), mime)
        res = self._request(
            "POST", f"{UPLOAD}/files",
            params={"uploadType": "resumable", "fields": "id,name",
                    "supportsAllDrives": "true"},
            json={"name": name, "parents": [folder_id]},
            headers={"x-upload-content-type": mime,
                     "x-upload-content-length": str(size)},
        )
        res.raise_for_status()
        session = res.headers["location"]
        offset = 0
        with open(path, "rb") as fh:
            while offset < size:
                fh.seek(offset)
                chunk = fh.read(CHUNK)
                end = offset + len(chunk) - 1
                for attempt in range(5):
                    r = requests.put(
                        session,
                        data=chunk,
                        headers={**self._headers(),
                                 "content-range": f"bytes {offset}-{end}/{size}",
                                 "content-length": str(len(chunk)),
                                 "content-type": mime},
                        timeout=600,
                    )
                    if r.status_code in (200, 201):
                        if progress_cb:
                            progress_cb(size, size)
                        return r.json()["id"]
                    if r.status_code == 308:
                        # Drive acknowledges an inclusive byte range.
                        acknowledged = r.headers.get("range")
                        if acknowledged:
                            next_offset = int(acknowledged.rsplit("-", 1)[1]) + 1
                            if offset < next_offset <= end + 1:
                                offset = next_offset
                                if progress_cb:
                                    progress_cb(offset, size)
                                break
                    if r.status_code in (308, 503, 429):
                        time.sleep(2 ** attempt * 2)
                        continue
                    r.raise_for_status()
                else:
                    raise RuntimeError(f"resumable upload stalled at {offset}/{size}")
        raise RuntimeError("upload did not complete")
