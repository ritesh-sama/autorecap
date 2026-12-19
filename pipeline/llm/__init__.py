"""LLM provider abstraction.

Swap implementations by setting LLM_PROVIDER=gemini|groq|ollama (repo variable).
Every provider exposes the same generate() surface used by the pipeline stages.
"""

from __future__ import annotations

from .base import BaseProvider, LLMError  # noqa: F401


def get_provider(cfg, settings: dict) -> BaseProvider:
    provider = (cfg.llm_provider or "gemini").lower()
    if provider == "ollama":
        from .ollama import OllamaProvider
        return OllamaProvider(cfg.ollama_url, cfg.ollama_model)
    if provider == "groq":
        from .groq import GroqProvider
        if not cfg.groq_api_key:
            raise LLMError("GROQ_API_KEY is not set. Add it as a GitHub Actions secret.")
        return GroqProvider(cfg.groq_api_key)
    if provider == "gemini":
        from .gemini import GeminiProvider
        if not cfg.gemini_api_key:
            raise LLMError(
                "GEMINI_API_KEY is not set. Add it as a GitHub Actions secret "
                "(or switch LLM_PROVIDER to ollama)."
            )
        return GeminiProvider(cfg.gemini_api_key, settings.get("llm_model", "gemini-3.5-flash-lite"))
    raise LLMError(f"unknown LLM_PROVIDER '{provider}' (expected gemini|groq|ollama)")
