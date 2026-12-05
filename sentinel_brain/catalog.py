"""Service catalog: `config/services.yaml` -> validated, immutable `Catalog`."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Criticality = Literal["critical", "high", "medium", "low"]
NodeKind = Literal["service", "database", "cache"]

CRITICALITY_WEIGHT: dict[Criticality, float] = {
    "critical": 1.0,
    "high": 0.75,
    "medium": 0.5,
    "low": 0.25,
}


class CatalogError(ValueError):
    """services.yaml is missing, unreadable or invalid."""


class SLO(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    latency_p95_ms: float = Field(gt=0)
    error_rate: float = Field(ge=0, le=1)


class ServiceSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")
    kind: NodeKind = "service"
    criticality: Criticality
    owner: str = "unowned"
    user_facing: bool = False
    slo: SLO | None = None
    depends_on: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _slo_only_for_services(self) -> ServiceSpec:
        if self.kind == "service" and self.slo is None:
            raise ValueError(f"service {self.name!r} needs an slo")
        if self.name in self.depends_on:
            raise ValueError(f"{self.name!r} depends on itself")
        return self


class Catalog(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    services: tuple[ServiceSpec, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Catalog:
        names = [s.name for s in self.services]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise ValueError(f"duplicate service names: {sorted(dupes)}")
        known = set(names)
        for spec in self.services:
            unknown = set(spec.depends_on) - known
            if unknown:
                raise ValueError(f"{spec.name!r} depends on unknown {sorted(unknown)}")
        return self

    def get(self, name: str) -> ServiceSpec | None:
        return next((s for s in self.services if s.name == name), None)

    def names(self) -> list[str]:
        return [s.name for s in self.services]

    def app_services(self) -> list[ServiceSpec]:
        """Only kind=service (the ones with metrics, SLOs and containers Sentinel may act on)."""
        return [s for s in self.services if s.kind == "service"]

    def declared_edges(self) -> list[tuple[str, str]]:
        return [(s.name, dep) for s in self.services for dep in s.depends_on]


def parse_catalog(text: str) -> Catalog:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CatalogError(f"services.yaml is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict) or "services" not in raw:
        raise CatalogError("services.yaml must be a mapping with a top-level 'services' list")
    try:
        return Catalog.model_validate(raw)
    except ValidationError as exc:
        raise CatalogError(f"services.yaml is invalid: {exc}") from exc


def load_catalog(path: Path) -> Catalog:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogError(f"cannot read {path}: {exc}") from exc
    return parse_catalog(text)
