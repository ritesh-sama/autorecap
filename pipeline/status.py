"""Worker API client: status reporting, config fetch, Google token.

Every call carries the X-Pipeline-Secret header. Status reports are retried
with backoff — telemetry should never kill a healthy pipeline, but the initial
config fetch is fatal if it fails (we can't run without settings).
"""

from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger("autorecap")


class WorkerError(RuntimeError):
    pass


class WorkerClient:
    def __init__(self, worker_url: str, secret: str, job_id: str, run_url: str = ""):
        self.base = worker_url.rstrip("/")
        self.secret = secret
        self.job_id = job_id
        self.run_url = run_url
        self.session = requests.Session()
        self._headers = {"x-pipeline-secret": secret, "content-type": "application/json"}
        self._terminal_reported = False

    # ── low level ────────────────────────────────────────────────────────
    def _req(self, method: str, path: str, json_body=None, retries: int = 3,
             timeout: int = 30, fatal: bool = False) -> dict:
        url = f"{self.base}{path}"
        last = None
        for attempt in range(retries):
            try:
                res = self.session.request(
                    method, url, json=json_body, headers=self._headers, timeout=timeout,
                )
                if res.status_code >= 500:
                    raise WorkerError(f"HTTP {res.status_code}: {res.text[:200]}")
                if res.status_code >= 400:
                    # 4xx: retrying won't help except transiently — still give it one shot
                    if res.status_code in (429,) and attempt < retries - 1:
                        time.sleep(2 ** attempt * 5)
                        continue
                    msg = f"HTTP {res.status_code}: {res.text[:300]}"
                    if fatal:
                        raise WorkerError(msg)
                    log.warning("worker call failed %s %s: %s", method, path, msg)
                    return {}
                try:
                    return res.json() or {}
                except ValueError:
                    return {}
            except Exception as e:  # noqa: BLE001 — network blips
                last = e
                if attempt < retries - 1:
                    time.sleep(2 ** attempt * 3)
        if fatal:
            raise WorkerError(f"worker unreachable after {retries} tries: {last}")
        log.warning("worker call %s %s failed (non-fatal): %s", method, path, last)
        return {}

    # ── public ───────────────────────────────────────────────────────────
    def get_config(self) -> dict:
        """{job: {...}, settings: {...}} — fatal on failure."""
        return self._req("GET", f"/internal/jobs/{self.job_id}/config", fatal=True)

    def dispatch_next(self, stage, progress, message):
        # Dispatch is not idempotent. Never retry a POST on a lost response.
        body = dict(status="running", stage=stage, progress=progress,
                    message=message, result={"next_stage": stage})
        if self.run_url:
            body["run_url"] = self.run_url
        reply = self._req("POST", f"/internal/jobs/{self.job_id}/status",
                          body, retries=1, timeout=60)
        if reply.get("ignored"):
            return
        # Older Workers return the pre-dispatch status even on GitHub failure.
        job = self.get_config()["job"]
        if job["status"] == "failed":
            raise WorkerError(job.get("error") or "Dispatch failed")
        if job["status"] == "running" and job.get("message") == message:
            raise WorkerError("Worker did not confirm dispatch")
        if not reply.get("ok") and job.get("message") != f"Chained run dispatched (stage={stage}).":
            raise WorkerError("No acknowledgement for dispatch")

    def report(self, *, status=None, stage=None, progress=None, message=None,
               error=None, result=None) -> dict:
        body = {}
        if status is not None:
            body["status"] = status
        if stage is not None:
            body["stage"] = stage
        if progress is not None:
            body["progress"] = progress
        if message is not None:
            body["message"] = str(message)[:490]
        if error is not None:
            body["error"] = str(error)[:990]
        if self.run_url:
            body["run_url"] = self.run_url
        if result is not None:
            body["result"] = result
        if status in ("completed", "failed", "cancelled", "awaiting_review",
                      "upload_failed_quota"):
            self._terminal_reported = True
        return self._req("POST", f"/internal/jobs/{self.job_id}/status", body)

    @property
    def terminal_reported(self) -> bool:
        return self._terminal_reported

    def google_token(self) -> str:
        data = self._req("GET", "/internal/google-token", retries=3, fatal=True)
        token = data.get("access_token")
        if not token:
            raise WorkerError("no google access token available (connect Google in the dashboard)")
        return token
