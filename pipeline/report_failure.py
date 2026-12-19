#!/usr/bin/env python3
"""Safety net for .github/workflows/recap.yml (`if: always() && (failure() || cancelled())`).

If the pipeline process died hard (OOM, segfault, install failure) without
reporting a terminal status, this script reports `failed` to the Worker with
the last known stage. No-ops when the pipeline already reported a terminal
state (state.json `terminal` flag).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests


def main() -> int:
    worker = (os.environ.get("WORKER_URL") or "").rstrip("/")
    secret = os.environ.get("PIPELINE_SECRET") or ""
    job_id = os.environ.get("JOB_ID") or ""
    if not (worker and secret and job_id):
        print("report_failure: missing WORKER_URL/PIPELINE_SECRET/JOB_ID — nothing to do")
        return 0

    work_dir = Path(os.environ.get("WORK_DIR") or
                    Path(__file__).resolve().parent / "work")
    state_path = work_dir / f"job_{job_id}" / "state.json"
    stage = "setup"
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if state.get("terminal"):
                print("report_failure: pipeline already reported a terminal status")
                return 0
            stage = state.get("last_stage") or "setup"
        except (ValueError, OSError):
            pass

    # Do not overwrite an explicit cancellation or a newer runner.
    try:
        from status import WorkerClient
        current = WorkerClient(worker, secret, job_id).get_config()["job"]
        if current["status"] not in ("running", "queued"):
            return 0
        run_id = os.getenv("GITHUB_RUN_ID")
        if (current["status"] == "running" and run_id and current.get("github_run_url")
                and not current["github_run_url"].endswith("/" + run_id)):
            return 0
    except Exception:
        print("Could not verify runner ownership, skipping fallback")
        return 0

    body = {
        "status": "failed",
        "stage": stage,
        "error": f"Runner aborted during stage '{stage}' (see the Actions log for the "
                 f"exact error — e.g. install failure, OOM, or runner timeout).",
        "message": "pipeline crashed",
    }
    for attempt in range(3):
        try:
            res = requests.post(
                f"{worker}/internal/jobs/{job_id}/status",
                json=body,
                headers={"x-pipeline-secret": secret,
                         "content-type": "application/json"},
                timeout=30,
            )
            print(f"report_failure: HTTP {res.status_code} {res.text[:200]}")
            if res.ok:
                return 0
        except requests.RequestException as e:
            print(f"report_failure: attempt {attempt + 1} failed: {e}")
    # Never fail the workflow step itself — the failure is already visible.
    return 0


if __name__ == "__main__":
    sys.exit(main())
