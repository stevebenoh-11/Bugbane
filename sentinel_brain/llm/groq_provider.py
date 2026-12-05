"""Groq over its OpenAI-compatible endpoint (D-091). The wire format, retries, schema and
reasoning-effort fallbacks live in `openai_compat.py`. Groq-hosted GPT-OSS models accept
`reasoning_effort` (low | medium | high); models that reject it get it dropped after one 400."""

from __future__ import annotations

from sentinel_brain.llm.openai_compat import OpenAICompatProvider

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1/"

__all__ = ["DEFAULT_BASE_URL", "GroqProvider"]


class GroqProvider(OpenAICompatProvider):
    name = "groq"
    default_base_url = DEFAULT_BASE_URL
