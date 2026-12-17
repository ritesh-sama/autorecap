"""TTS interface — the single place to change the narration voice/model.

CHOSEN MODEL: Kyutai **Pocket TTS** (`pip install pocket-tts`, HF: kyutai/pocket-tts)
  • Jan 2026 release, ~100 M params (English 6-layer distilled), runs on CPU in
    real time (~6× realtime on an M4; ~2–4× on GitHub's 2–4 vCPU runners) —
    a 20 % recap narration (~15–25 min of speech) synthesizes in ~5–12 min.
  • Voice conditioning from kyutai/tts-voices embeddings (same catalog).
  • Python API verified from kyutai-labs/pocket-tts README:
        TTSModel.load_model() → get_state_for_audio_prompt(voice) → generate_audio(...)

WHY NOT the 1.6B (kyutai/tts-1.6b-en_fr)? The task allows it only "if feasible
on CPU". Its model card targets <24 GB GPUs for full precision; on a CPU-only
GitHub Actions runner a 2 h movie's ~25-min narration would blow the 6-hour job
budget alongside ffmpeg/Whisper/scene work. Pocket TTS is Kyutai's own
CPU-friendly model — exactly the fallback the task prescribes.

DEFAULT VOICE: `cosette` — her Prompt clip is speaker "ex04" from Expresso, the
same speaker Kyutai uses for the published "calm" mood voice (see HF
simanlaci/pocket-tts-mood-voices: calm.safetensors ← ex04-ex02_calm_002).
Swap the backend by implementing TTSBackend and returning it from get_backend().

SPEED: Pocket TTS has no native rate parameter, so `speed` (0.75–1.25) is applied
with ffmpeg atempo (pitch-preserving) after synthesis, then loudness is
normalized to -16 LUFS so every clip matches before concatenation.
"""

from __future__ import annotations

import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from util import ffprobe_duration, log

# Keep in sync with VOICES in src/db.ts (dashboard settings list).
VOICE_LIST = [
    {"id": "cosette", "label": "Cosette (default)",
     "note": "Expresso speaker — same voice Kyutai uses for its calm mood reference"},
    {"id": "eve", "label": "Eve", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "mary", "label": "Mary", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "fantine", "label": "Fantine", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "jane", "label": "Jane", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "anna", "label": "Anna", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "vera", "label": "Vera", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "alba", "label": "Alba", "note": "Alba MacKenna voice donation (CC BY 4.0)"},
    {"id": "george", "label": "George", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "michael", "label": "Michael", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "paul", "label": "Paul", "note": "VCTK corpus (CC BY 4.0)"},
    {"id": "jean", "label": "Jean", "note": "EARS dataset (CC BY-NC 4.0 — non-commercial)"},
]

# Pocket TTS --language values (CLI docs); non-English use the bigger 24-layer models.
_LANG_MAP = {
    "en": "english", "fr": "french_24l", "de": "german_24l", "es": "spanish_24l",
    "pt": "portuguese_24l", "it": "italian_24l", "nl": "dutch_24l",
}


class TTSBackend:
    """Interface: one backend instance per job (model loaded once)."""

    name = "abstract"

    def synthesize_wav(self, text: str, out_path: Path, speed: float = 1.0) -> float:
        """Write a mono WAV of `text` to out_path; return exact duration (s)."""
        raise NotImplementedError


class PocketTTSBackend(TTSBackend):
    name = "pocket-tts"

    def __init__(self, language: str = "en", voice: str = "cosette"):
        from pocket_tts import TTSModel  # deferred: heavy import

        lang = _LANG_MAP.get(language, "english") if language not in ("", "auto") else "english"
        try:
            self.model = TTSModel.load_model(language=lang)
        except TypeError:
            # Older/newer signature without language kwarg → default english model.
            log.warning("pocket-tts load_model(language=…) unsupported; using default")
            self.model = TTSModel.load_model()
        except Exception as e:  # noqa: BLE001 — fall back to default english weights
            log.warning("pocket-tts language '%s' unavailable (%s); using english", lang, e)
            self.model = TTSModel.load_model()
        self.voice = voice
        self.voice_state = self.model.get_state_for_audio_prompt(voice)
        self.sample_rate = int(getattr(self.model, "sample_rate", 24000))
        log.info("Pocket TTS ready (voice=%s, sr=%d)", voice, self.sample_rate)

    def synthesize_wav(self, text: str, out_path: Path, speed: float = 1.0) -> float:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        audio = self.model.generate_audio(self.voice_state, text)
        pcm = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
        pcm = np.clip(pcm.astype(np.float32), -1.0, 1.0)
        int16 = (pcm * 32767.0).astype("<i2")

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(int16.tobytes())

        try:
            filters = []
            if abs(speed - 1.0) > 0.01:
                filters.append(f"atempo={max(0.5, min(2.0, speed)):.3f}")
            # Single-pass loudness normalization → consistent narration level.
            filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
            cmd = ["ffmpeg", "-y", "-i", str(tmp_path), "-af", ",".join(filters),
                   "-ar", str(self.sample_rate), "-ac", "1", "-c:a", "pcm_s16le",
                   str(out_path)]
            subprocess.run(cmd, check=True, capture_output=True)
        finally:
            tmp_path.unlink(missing_ok=True)
        return ffprobe_duration(out_path)


class KyutaiDSMTTS16B(TTSBackend):
    """Placeholder for kyutai/tts-1.6b-en_fr (delayed-streams-modeling).

    Only swap to this if you move rendering to a GPU runner. Sketch:

        pip install "moshi>=0.2.11" "safetensors<0.6" sphn
        from moshi.models.loaders import CheckpointInfo
        from moshi.models.tts import DEFAULT_DSM_TTS_REPO, TTSModel
        ckpt = CheckpointInfo.from_hf_repo(DEFAULT_DSM_TTS_REPO)
        tts = TTSModel.from_checkpoint_info(ckpt, n_q=32, temp=0.6,
                                            device=torch.device("cpu"))
        entries = tts.prepare_script([text], padding_between=1)
        vpath = tts.get_voice_path(voice_wav)          # from kyutai/tts-voices
        attrs = tts.make_condition_attributes([vpath], cfg_coef=2.0)
        # stream frames via tts.generate(...) + tts.mimi.decode(frame)

    CPU-only it is NOT feasible within the 6-hour Actions budget → kept as docs.
    """

    def __init__(self, *_, **__):
        raise RuntimeError(
            "Kyutai 1.6B DSM TTS is not enabled: it requires GPU-class hardware. "
            "Use PocketTTSBackend (default) — see module docstring."
        )


def get_backend(settings: dict) -> TTSBackend:
    language = settings.get("language", "en")
    voice = settings.get("voice", "cosette") or "cosette"
    return PocketTTSBackend(language=language, voice=voice)
