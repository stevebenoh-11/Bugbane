import pytest

from shoplite.downstream import DnsRoundRobinResolver


@pytest.mark.unit
async def test_resolver_round_robins_across_all_replicas() -> None:
    async def lookup(host: str, port: int) -> list[str]:
        return ["10.0.0.3", "10.0.0.2", "10.0.0.3"]

    resolver = DnsRoundRobinResolver(lookup=lookup)

    picks = [await resolver.pick("orders", 8001) for _ in range(4)]

    assert picks == ["10.0.0.2", "10.0.0.3", "10.0.0.2", "10.0.0.3"]


@pytest.mark.unit
async def test_resolver_caches_lookups_briefly() -> None:
    calls: list[str] = []

    async def lookup(host: str, port: int) -> list[str]:
        calls.append(host)
        return ["10.0.0.2"]

    resolver = DnsRoundRobinResolver(lookup=lookup)

    for _ in range(5):
        await resolver.pick("orders", 8001)

    assert calls == ["orders"]


@pytest.mark.unit
async def test_resolver_raises_when_no_address_is_found() -> None:
    async def lookup(host: str, port: int) -> list[str]:
        return []

    resolver = DnsRoundRobinResolver(lookup=lookup)

    with pytest.raises(OSError, match="orders"):
        await resolver.pick("orders", 8001)
