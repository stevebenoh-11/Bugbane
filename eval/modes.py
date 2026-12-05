"""Evaluation modes (D-071): `ai` = the brain's configured LLM; `rules_only` = deterministic RCA.

Uses the runtime LLM toggle (`GET/PUT /api/settings/llm`, admin):
  GET -> {"provider": "anthropic|none|broken|...", "configured": "<env provider>",
          "status": "ok|disabled|degraded|down"}
  PUT {"provider": "default"|"none"|"broken"}   ("default" = back to the env-configured provider)

`rules_only` sets `none` before its runs; `LlmControl.restore()` puts back the provider found at
the start (call it in a `finally`, so errors and Ctrl-C restore it too). Without the toggle (older
brain), `rules_only` can only run when the brain's LLM is already disabled; `ai` always runs and is
flagged degraded whenever the LLM is not `ok` (its numbers are then the fallback's, reported as
such).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Final, Literal

from eval.client import Brain, get_optional

Mode = Literal["ai", "rules_only"]
MODES: Final[tuple[Mode, ...]] = ("ai", "rules_only")
LLM_SETTINGS: Final = "/api/settings/llm"
SETTABLE: Final = frozenset({"default", "none", "broken"})


class ModeUnavailable(RuntimeError):
    """The mode cannot be measured honestly on this brain."""


@dataclass
class ModeInfo:
    mode: str
    toggle: str  # available | unavailable
    provider: str | None = None  # active provider during the mode
    configured: str | None = None  # env-configured provider
    llm_status: str | None = None  # ok | disabled | degraded | down | unknown
    degraded: bool = False  # ai mode without a working LLM
    skipped: bool = False
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def parse_modes(value: str) -> list[Mode]:
    v = value.strip().lower()
    if v == "both":
        return list(MODES)
    if v == "ai":
        return ["ai"]
    if v in ("rules_only", "rules-only", "rules"):
        return ["rules_only"]
    raise ValueError(f"MODE must be ai, rules_only or both, got {value!r}")


class LlmControl:
    """Switches the brain's LLM provider per mode and restores the original one."""

    def __init__(self, brain: Brain, log: Callable[[str], None] = print) -> None:
        self.brain = brain
        self.log = log
        self._original: str | None = None  # PUT value that restores the starting provider
        self._changed = False

    def probe(self) -> dict[str, Any] | None:
        got = get_optional(self.brain, LLM_SETTINGS)
        return dict(got) if isinstance(got, dict) else None

    def _health_llm(self) -> str:
        health = self.brain.get("/api/health")
        return str((health.get("components") or {}).get("llm") or "unknown")

    def _remember(self, current: dict[str, Any]) -> None:
        if self._original is not None:
            return
        provider = str(current.get("provider") or "")
        configured = str(current.get("configured") or "")
        self._original = provider if provider in SETTABLE and provider != configured else "default"

    def _put(self, provider: str) -> dict[str, Any]:
        got = self.brain.send("PUT", LLM_SETTINGS, {"provider": provider})
        self._changed = True
        return dict(got) if isinstance(got, dict) else {}

    def prepare(self, mode: Mode) -> ModeInfo:
        current = self.probe()
        if current is None:
            return self._prepare_without_toggle(mode)
        self._remember(current)
        info = ModeInfo(mode=mode, toggle="available", configured=current.get("configured"))
        if mode == "rules_only":
            if current.get("provider") != "none":
                self._put("none")
            after = self.probe() or {}
            if after.get("provider") != "none":
                raise ModeUnavailable(
                    f"PUT {LLM_SETTINGS} none did not take effect (provider "
                    f"{after.get('provider')!r})"
                )
            info.provider, info.llm_status = "none", str(after.get("status") or "disabled")
            info.notes.append("LLM switched off at runtime (provider none): deterministic RCA")
            return info
        if current.get("provider") in ("none", "broken") and current.get("configured") not in (
            None,
            "none",
        ):
            self._put("default")
            current = self.probe() or current
        info.provider = current.get("provider")
        info.llm_status = str(current.get("status") or self._health_llm())
        if info.llm_status != "ok":
            info.degraded = True
            info.notes.append(
                f"LLM status {info.llm_status!r} (provider {info.provider!r}, configured "
                f"{info.configured!r}): 'ai' runs used the deterministic fallback, so they do "
                "not measure the LLM"
            )
        return info

    def _prepare_without_toggle(self, mode: Mode) -> ModeInfo:
        status = self._health_llm()
        info = ModeInfo(mode=mode, toggle="unavailable", llm_status=status)
        if mode == "rules_only":
            if status != "disabled":
                info.skipped = True
                raise ModeUnavailable(
                    f"{LLM_SETTINGS} is not available on this brain and its LLM is {status!r}: "
                    "rules_only cannot be forced"
                )
            info.provider = "none"
            info.notes.append("LLM already disabled by configuration (no runtime toggle)")
            return info
        if status != "ok":
            info.degraded = True
            info.notes.append(
                f"LLM status {status!r} at start: 'ai' runs used the deterministic fallback, so "
                "they do not measure the LLM"
            )
        return info

    def restore(self) -> None:
        """Put the starting provider back (no-op when nothing was changed)."""
        if not self._changed or self._original is None:
            return
        try:
            self._put(self._original)
            self._changed = False
            self.log(f"LLM provider restored ({self._original})")
        except Exception as exc:  # best effort: report, never mask the original error
            self.log(
                f"WARNING: could not restore the LLM provider ({type(exc).__name__}: {exc}); "
                f"restore it with PUT {LLM_SETTINGS} {{'provider': '{self._original}'}}"
            )
