"""Runtime configuration for the AutoRecap pipeline.

All secrets come from GitHub Actions secrets/vars — never from code:
  WORKER_URL        (var)     https://autorecap-api.<sub>.workers.dev
  PIPELINE_SECRET   (secret)  shared X-Pipeline-Secret header
  GEMINI_API_KEY    (secret)  Gemini API key (free tier) — for LLM_PROVIDER=gemini
  GROQ_API_KEY      (secret)  Groq API key — for LLM_PROVIDER=groq
  LLM_PROVIDER      (var, optional)  gemini (default) | groq | ollama
  OLLAMA_URL        (var, optional)  http://localhost:11434 for local Ollama
  OLLAMA_MODEL      (var, optional)  e.g. llama3.2
  JOB_ID, FILE_ID   (workflow_dispatch inputs)
  STAGE             (workflow_dispatch input) — resume point
  WORK_DIR          runner temp dir for intermediates
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

STAGES = [
    "download", "probe", "transcribe", "scenes", "understand", "script",
    "tts", "visuals", "assemble", "metadata", "upload",
]

# Stage → progress % reported to the dashboard.
STAGE_PROGRESS = {
    "download": 5, "probe": 10, "transcribe": 20, "scenes": 35,
    "understand": 45, "script": 55, "tts": 65, "visuals": 80,
    "assemble": 85, "metadata": 90, "upload": 95,
}

# Split-mode boundaries: after finishing `after`, a chained run may start at `next`.
CHAIN_BOUNDARIES = {"script": "tts", "tts": "visuals"}


@dataclass
class Config:
    worker_url: str
    pipeline_secret: str
    gemini_api_key: str
    groq_api_key: str
    llm_provider: str
    ollama_url: str
    ollama_model: str
    job_id: str
    file_id: str
    start_stage: str
    work_dir: Path
    run_url: str
    chain_after_min: int = 45  # split-mode threshold (minutes of elapsed analysis)

    @property
    def base_url(self) -> str:
        return self.worker_url.rstrip("/")


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def load() -> Config:
    missing = [k for k in ("WORKER_URL", "PIPELINE_SECRET", "JOB_ID", "FILE_ID")
               if not _env(k)]
    if missing:
        raise SystemExit(
            f"Missing required environment variables: {', '.join(missing)}. "
            "They must be provided by the workflow (see .github/workflows/recap.yml)."
        )

    start = _env("STAGE")
    if start and start not in STAGES:
        raise SystemExit(f"Invalid STAGE '{start}'. Expected one of: {', '.join(STAGES)}")

    server = _env("GITHUB_SERVER_URL", "https://github.com")
    repo = _env("GITHUB_REPOSITORY")
    run_id = _env("GITHUB_RUN_ID")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else ""

    work_root = Path(_env("WORK_DIR") or Path(__file__).resolve().parent / "work")
    work_dir = work_root / f"job_{_env('JOB_ID')}"

    return Config(
        worker_url=_env("WORKER_URL").rstrip("/"),
        pipeline_secret=_env("PIPELINE_SECRET"),
        gemini_api_key=_env("GEMINI_API_KEY"),
        groq_api_key=_env("GROQ_API_KEY"),
        llm_provider=(_env("LLM_PROVIDER", "gemini") or "gemini").lower(),
        ollama_url=_env("OLLAMA_URL", "http://localhost:11434"),
        ollama_model=_env("OLLAMA_MODEL", "llama3.2"),
        job_id=_env("JOB_ID"),
        file_id=_env("FILE_ID"),
        start_stage=start,
        work_dir=work_dir,
        run_url=run_url,
        chain_after_min=int(_env("CHAIN_AFTER_MIN", "45") or 45),
    )
