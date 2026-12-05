"""Everything a router needs, built once per app instance."""

import random
from dataclasses import dataclass

from shoplite.cache import PriceCache
from shoplite.chaos import ChaosState
from shoplite.downstream import CircuitBreakers, Downstream
from shoplite.eventlog import EventLog
from shoplite.metrics import Metrics
from shoplite.settings import Settings
from shoplite.store import Store


@dataclass(frozen=True)
class AppContext:
    settings: Settings
    metrics: Metrics
    log: EventLog
    chaos: ChaosState
    breakers: CircuitBreakers
    rng: random.Random
    store: Store | None = None
    cache: PriceCache | None = None
    downstream: Downstream | None = None

    def require_store(self) -> Store:
        if self.store is None:
            raise RuntimeError(f"{self.settings.service} was built without a store")
        return self.store

    def require_downstream(self) -> Downstream:
        if self.downstream is None:
            raise RuntimeError(f"{self.settings.service} was built without downstream services")
        return self.downstream
