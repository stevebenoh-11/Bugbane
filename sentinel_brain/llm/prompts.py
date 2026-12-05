"""Versioned prompts (BUILD_PLAN 8.10): `sentinel_brain/llm/prompts/<name>.md`.

Each file starts with `<!-- version: N -->`; the version is stored with every LLM call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).with_name("prompts")
_VERSION = re.compile(r"^<!--\s*version:\s*([\w.-]+)\s*-->\s*\n", re.MULTILINE)


class PromptError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Prompt:
    name: str
    version: str  # "<name>@<N>", stored in llm_calls
    text: str


@cache
def load_prompt(name: str) -> Prompt:
    path = PROMPTS_DIR / f"{name}.md"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptError(f"prompt {name!r} not found at {path}") from exc
    m = _VERSION.match(raw)
    if m is None:
        raise PromptError(f"prompt {name!r} must start with '<!-- version: N -->'")
    return Prompt(name=name, version=f"{name}@{m.group(1)}", text=raw[m.end() :].strip())
