import pytest

from shoplite.settings import Settings, SettingsError

BASE_ENV = {
    "SERVICE_NAME": "orders",
    "CHAOS_ENABLED": "true",
    "CHAOS_TOKEN": "chaos",
    "SHOP_ADMIN_TOKEN": "admin",
    "DB_DSN": "postgresql://shop@shop-db/shop",
    "REDIS_URL": "redis://redis:6379/0",
}


@pytest.mark.unit
def test_from_env_reads_role_port_downstreams_and_db_usage() -> None:
    settings = Settings.from_env(BASE_ENV)

    assert settings.service == "orders"
    assert settings.port == 8001
    assert settings.downstreams == ("payments", "inventory")
    assert settings.uses_db
    assert settings.bug_mode == "none"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"SERVICE_NAME": "billing"}, "SERVICE_NAME"),
        ({"CHAOS_TOKEN": ""}, "CHAOS_TOKEN"),
        ({"SHOP_ADMIN_TOKEN": ""}, "SHOP_ADMIN_TOKEN"),
        ({"DB_DSN": ""}, "DB_DSN"),
        ({"REDIS_URL": ""}, "REDIS_URL"),
        ({"BUG_MODE": "weird"}, "BUG_MODE"),
    ],
)
def test_from_env_rejects_invalid_configuration(override: dict[str, str], message: str) -> None:
    with pytest.raises(SettingsError, match=message):
        Settings.from_env({**BASE_ENV, **override})


@pytest.mark.unit
def test_chaos_token_is_optional_when_chaos_is_disabled() -> None:
    settings = Settings.from_env({**BASE_ENV, "CHAOS_ENABLED": "false", "CHAOS_TOKEN": ""})

    assert not settings.chaos_enabled


@pytest.mark.unit
def test_gateway_needs_no_database() -> None:
    env = {"SERVICE_NAME": "gateway", "SHOP_ADMIN_TOKEN": "admin"}

    settings = Settings.from_env(env)

    assert settings.port == 8080
    assert not settings.uses_db
    assert settings.downstreams == ("orders", "inventory")
