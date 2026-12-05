"""Google Gemini over its OpenAI-compatible endpoint (D-090). The wire format, retries, schema and
reasoning-effort fallbacks and thought-signature echo live in `openai_compat.py`."""

from __future__ import annotations

from sentinel_brain.llm.openai_compat import REASONING_EFFORTS, OpenAICompatProvider

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

__all__ = ["DEFAULT_BASE_URL", "REASONING_EFFORTS", "GeminiProvider"]


class GeminiProvider(OpenAICompatProvider):
    name = "gemini"
    default_base_url = DEFAULT_BASE_URL
