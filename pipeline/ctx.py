"""Shared per-job context: paths, state persistence, lazy singletons."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from config import Config, STAGE_PROGRESS
from status import WorkerClient
from util import log, save_json, load_json


class Context:
    def __init__(self, cfg: Config, client: WorkerClient, job: dict, settings: dict):
        self.cfg = cfg
        self.client = client
        self.job = job
        self.settings = settings
        self.workdir = cfg.work_dir
        self.outdir = self.workdir / "out"
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.workdir / "state.json"
        self.state: dict = load_json(self.state_path, {}) or {}
        self.state.setdefault("done", {})
        self.started_monotonic = time.monotonic()
        self._llm = None
        self._drive = None
        self._tts = None

    # ── state (resumability inside a run; also read by report_failure.py) ──
    def save_state(self):
        save_json(self.state_path, self.state)

    def stage_done(self, stage: str) -> bool:
        return stage in self.state.get("done", {})

    def flush_analysis(self):
        cache = getattr(self._llm, "cache", None)
        if cache:
            cache.flush()

    def mark_done(self, stage: str):
        self.flush_analysis()
        self.state.setdefault("done", {})[stage] = time.time()
        self.save_state()

    def set(self, key: str, value):
        self.state[key] = value
        self.save_state()

    def get(self, key: str, default=None):
        return self.state.get(key, default)

    def mark_terminal(self):
        self.state["terminal"] = True
        self.save_state()

    @property
    def elapsed_min(self) -> float:
        return (time.monotonic() - self.started_monotonic) / 60.0

    # ── reporting ────────────────────────────────────────────────────────
    def report(self, *, status=None, stage=None, message=None, progress=None,
               error=None, result=None):
        if progress is None and stage in STAGE_PROGRESS:
            progress = STAGE_PROGRESS[stage]
        self.client.report(
            status=status, stage=stage, progress=progress,
            message=message, error=error, result=result,
        )

    def stage_start(self, stage: str, message: str = ""):
        log.info("── stage %s ── %s", stage, message)
        self.state["last_stage"] = stage
        self.save_state()
        self.report(stage=stage, message=message or f"stage {stage} started")

    # ── lazy singletons ──────────────────────────────────────────────────
    def llm(self):
        if self._llm is None:
            from llm import get_provider
            self._llm = get_provider(self.cfg, self.settings)
            if hasattr(self._llm, "cache"):
                from llm.checkpoint import AnalysisCache
                self._llm.cache = AnalysisCache(self)
        return self._llm

    def drive(self):
        if self._drive is None:
            from gdrive import Drive
            self._drive = Drive(self.client)
        return self._drive

    def tts(self):
        if self._tts is None:
            from tts import get_backend
            self._tts = get_backend(self.settings)
        return self._tts

    # ── common paths ─────────────────────────────────────────────────────
    def source_path(self) -> Optional[Path]:
        for p in sorted(self.workdir.glob("source.*")):
            if p.suffix.lower() != ".srt":
                return p
        return None

    def srt_path(self) -> Optional[Path]:
        p = self.workdir / "source.srt"
        return p if p.exists() else None

    @property
    def duration(self) -> float:
        return float(self.get("duration") or 0)

    @property
    def target_sec(self) -> float:
        return float(self.get("target_sec") or 0)

    @property
    def target_words(self) -> int:
        return int(self.get("target_words") or 0)

    # ── Drive work bundle (transport for split runs + crash recovery) ────
    def bundle_path(self) -> Path:
        return self.workdir / "bundle.json"

    def upload_bundle(self, extra: dict | None = None) -> str:
        """Persist analysis outputs to the app-owned "AutoRecap Work" folder."""
        bundle = {
            "version": 1,
            "job_id": self.cfg.job_id,
            "file_id": self.cfg.file_id,
            "duration": self.get("duration"),
            "target_sec": self.get("target_sec"),
            "target_words": self.get("target_words"),
            "transcript": self.get("transcript"),
            "scenes": self.get("scenes"),
            "outline": self.get("outline"),
            "script": self.get("script"),
            "section_durs": self.get("section_durs"),
            "metadata": self.get("metadata"),
        }
        if extra:
            bundle.update(extra)
        save_json(self.bundle_path(), bundle)
        folder = self.drive().ensure_folder("AutoRecap Work")
        fid = self.drive().upload_small(
            folder, f"autorecap-work-{self.cfg.job_id}.json",
            self.bundle_path().read_bytes(), "application/json",
        )
        log.info("uploaded work bundle %s", fid)
        return fid

    def download_bundle(self) -> dict:
        folder = self.drive().ensure_folder("AutoRecap Work")
        name = f"autorecap-work-{self.cfg.job_id}.json"
        for f in sorted(self.drive().list_folder(folder), key=lambda item: item["createdTime"], reverse=True):
            if f["name"] == name:
                self.drive().download(f["id"], self.bundle_path())
                bundle = json.loads(self.bundle_path().read_text(encoding="utf-8"))
                if bundle.get("job_id") != self.cfg.job_id or bundle.get("file_id") != self.cfg.file_id:
                    raise ValueError("Work bundle belongs to another job or source")
                return bundle
        raise FileNotFoundError(
            f"work bundle {name} not found — this run cannot resume from "
            f"stage '{self.cfg.start_stage}'. Re-run from 'download'."
        )

    def hydrate_from_bundle(self, bundle: dict):
        """Fill state from a downloaded bundle and mark earlier stages done."""
        for key in ("duration", "target_sec", "target_words", "transcript",
                    "scenes", "outline", "script", "section_durs", "metadata"):
            if bundle.get(key) is not None and self.get(key) is None:
                self.set(key, bundle[key])
        from config import STAGES
        idx = STAGES.index(self.cfg.start_stage)
        for s in STAGES[:idx]:
            self.mark_done(s)
        self.save_state()
