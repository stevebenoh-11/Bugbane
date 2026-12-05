"""LLM_PROVIDER=mock: deterministic replay of `sentinel_brain/llm/fixtures/*.json` (no network).

Selection: the Investigator / Diagnoser prompts contain a line `CANDIDATE: <service> <category>`
(the deterministic top candidate). The first fixture (by file name) whose `match.root_service`
and `match.category` equal it is used; otherwise the fixture with `"match": {"default": true}`.

Fixture format::

    {"scenario": "S5",
     "match": {"root_service": "inventory", "category": "dependency_failure"},
     "investigate": [{"name": "get_logs", "input": {...}}, ...],
     "rca": {... RCAResult JSON with placeholders ...},
     "mode": "invalid_json"}            # optional

- `chat_tools`: the k-th call of a conversation (k = assistant messages already in it) returns
  `investigate[k]` as one tool call; after the last step it returns a plain text turn (end_turn).
- `complete_json`: `json.dumps(rca)` with placeholders replaced: `$EV0`, `$EV1`, ... -> the n-th
  distinct `EV-NNNN` id in the prompt, in order of first appearance (clamped to the last one;
  `EV-0000` when the prompt has none); `$SERVICE` / `$CATEGORY` -> the CANDIDATE values.
- `"mode": "invalid_json"`: odd-numbered calls for that fixture return truncated JSON, even ones
  the valid RCA (exercises the Diagnoser's one-repair-retry path).

Token counts are fixed (1200 in / 300 out for RCA, 800 / 60 per tool turn) so cost is reproducible.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

from sentinel_brain.correlation.model import Category
from sentinel_brain.llm.provider import (
    LLMCallError,
    LLMUsage,
    Message,
    ToolCall,
    ToolSpec,
    ToolTurn,
)

DEFAULT_FIXTURES_DIR = Path(__file__).with_name("fixtures")
CANDIDATE_RE = re.compile(r"^[ \t]*CANDIDATE:[ \t]*(\S+)[ \t]+(\S+)", re.MULTILINE)
EVIDENCE_RE = re.compile(r"\bEV-\d{4,}\b")
PLACEHOLDER_RE = re.compile(r"\$(?:EV(\d+)|(SERVICE)|(CATEGORY))\b")
NO_EVIDENCE = "EV-0000"
CATEGORIES = frozenset(get_args(Category))
RCA_USAGE = (1200, 300)
TOOL_TURN_USAGE = (800, 60)


@dataclass(frozen=True, slots=True)
class Fixture:
    scenario: str
    root_service: str | None
    category: str | None
    default: bool
    investigate: tuple[dict[str, Any], ...]
    rca: dict[str, Any]
    mode: str | None = None


def _load(path: Path) -> Fixture:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: fixture must be a JSON object")
    match = raw.get("match")
    investigate = raw.get("investigate", [])
    rca = raw.get("rca")
    if (
        not isinstance(match, dict)
        or not isinstance(investigate, list)
        or not isinstance(rca, dict)
    ):
        raise ValueError(f"{path}: needs 'match' (object), 'investigate' (list), 'rca' (object)")
    for step in investigate:
        if not isinstance(step, dict) or not isinstance(step.get("name"), str):
            raise ValueError(f"{path}: every investigate step needs a 'name'")
    return Fixture(
        scenario=str(raw.get("scenario") or path.stem),
        root_service=match.get("root_service"),
        category=match.get("category"),
        default=bool(match.get("default", False)),
        investigate=tuple(investigate),
        rca=rca,
        mode=raw.get("mode"),
    )


def _prompt_text(system: str, messages: Sequence[Message]) -> str:
    parts = [system]
    for msg in messages:
        parts.append(msg.text)
        parts.extend(r.content for r in msg.tool_results)
    return "\n".join(parts)


class _Context:
    """Placeholder values for one request."""

    def __init__(self, text: str) -> None:
        m = CANDIDATE_RE.search(text)
        self.service: str | None = m.group(1) if m else None
        self.category: str | None = m.group(2) if m else None
        self.evidence: list[str] = list(dict.fromkeys(EVIDENCE_RE.findall(text)))

    def _sub(self, m: re.Match[str]) -> str:
        if m.group(1) is not None:
            if not self.evidence:
                return NO_EVIDENCE
            return self.evidence[min(int(m.group(1)), len(self.evidence) - 1)]
        if m.group(2) is not None:
            return self.service or "unknown"
        category = self.category
        return category if category is not None and category in CATEGORIES else "unknown"

    def fill(self, value: Any) -> Any:
        if isinstance(value, str):
            return PLACEHOLDER_RE.sub(self._sub, value)
        if isinstance(value, list):
            return [self.fill(v) for v in value]
        if isinstance(value, dict):
            return {k: self.fill(v) for k, v in value.items()}
        return value


class MockProvider:
    name = "mock"

    def __init__(self, fixtures_dir: Path = DEFAULT_FIXTURES_DIR) -> None:
        if not fixtures_dir.is_dir():
            raise FileNotFoundError(f"LLM fixtures directory not found: {fixtures_dir}")
        self.fixtures_dir = fixtures_dir
        self._fixtures = [_load(p) for p in sorted(fixtures_dir.glob("*.json"))]
        self._json_calls: dict[str, int] = {}

    @property
    def fixtures(self) -> tuple[Fixture, ...]:
        return tuple(self._fixtures)

    def _select(self, ctx: _Context) -> Fixture:
        for fx in self._fixtures:
            if (
                not fx.default
                and ctx.service is not None
                and (fx.root_service, fx.category) == (ctx.service, ctx.category)
            ):
                return fx
        for fx in self._fixtures:
            if fx.default:
                return fx
        raise LLMCallError(
            f"mock: no fixture for CANDIDATE {ctx.service} {ctx.category} and no default fixture",
            transient=False,
        )

    async def complete_json(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        schema: dict[str, Any],
        model: str,
        max_tokens: int,
        timeout_s: float,
    ) -> tuple[str, LLMUsage]:
        ctx = _Context(_prompt_text(system, messages))
        fx = self._select(ctx)
        n = self._json_calls.get(fx.scenario, 0)
        self._json_calls[fx.scenario] = n + 1
        text = json.dumps(ctx.fill(fx.rca))
        if fx.mode == "invalid_json" and n % 2 == 0:
            text = text[: len(text) // 2]  # truncated: not parseable
        usage = LLMUsage(model=model, input_tokens=RCA_USAGE[0], output_tokens=RCA_USAGE[1])
        return text, usage

    async def chat_tools(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        model: str,
        max_tokens: int,
        timeout_s: float,
    ) -> ToolTurn:
        ctx = _Context(_prompt_text(system, messages))
        fx = self._select(ctx)
        k = sum(1 for m in messages if m.role == "assistant")
        usage = LLMUsage(
            model=model, input_tokens=TOOL_TURN_USAGE[0], output_tokens=TOOL_TURN_USAGE[1]
        )
        if k < len(fx.investigate):
            step = fx.investigate[k]
            call = ToolCall(
                id=f"mock_call_{k}", name=step["name"], input=ctx.fill(step.get("input") or {})
            )
            assistant = Message(role="assistant", text=f"Checking {call.name}.", tool_calls=(call,))
            return ToolTurn(assistant=assistant, stop_reason="tool_use", usage=usage)
        text = (
            f"Investigation complete for {ctx.service or 'the incident'}: "
            "evidence collected, ready for diagnosis."
        )
        return ToolTurn(
            assistant=Message(role="assistant", text=text), stop_reason="end_turn", usage=usage
        )

    async def aclose(self) -> None:
        return None
