"""Checks the configuration must pass before a process starts."""

from unittest.mock import Mock

import pytest

from app.config.settings import SECRET_KEY_PLACEHOLDER, Settings, require_secret_key, settings
from app.http import factory as main
from app.worker import factory as worker
from services.auth.api.dependencies import get_oauth_config
from services.auth.config import settings as auth_settings
from services.auth.main import app as auth_app
from services.auth.worker import worker as auth_worker


def _settings(**overrides: object) -> Settings:
    """Settings built from explicit values only, whatever the local .env or environment holds."""
    return Settings(_env_file=None, **overrides)


@pytest.mark.parametrize(
    "secret_key",
    [
        pytest.param(SECRET_KEY_PLACEHOLDER, id="placeholder"),
        pytest.param("", id="empty"),
        pytest.param("k" * 31, id="one-character-short"),
    ],
)
def test_production_refuses_a_placeholder_or_short_secret_key(secret_key: str) -> None:
    config = _settings(ENVIRONMENT="production", SECRET_KEY=secret_key)

    with pytest.raises(ValueError, match="SECRET_KEY must be a random value of at least 32 characters") as refusal:
        require_secret_key(config)

    assert secret_key == "" or secret_key not in str(refusal.value), "the message must not repeat the key"


def test_production_accepts_a_secret_key_of_32_characters() -> None:
    require_secret_key(_settings(ENVIRONMENT="production", SECRET_KEY="k" * 32))


@pytest.mark.parametrize("environment", ["development", "test"])
def test_other_environments_run_on_the_placeholder(environment: str) -> None:
    config = _settings(ENVIRONMENT=environment)

    assert config.SECRET_KEY == SECRET_KEY_PLACEHOLDER
    require_secret_key(config)


@pytest.mark.parametrize("name", ["JWT_PUBLIC_KEYS", "JWT_PREVIOUS_PUBLIC_KEYS"])
def test_public_keys_are_read_under_the_current_and_the_former_name(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    # A deployment that was rotating its key under the former name keeps accepting the old tokens.
    monkeypatch.delenv("JWT_PUBLIC_KEYS", raising=False)
    monkeypatch.delenv("JWT_PREVIOUS_PUBLIC_KEYS", raising=False)
    monkeypatch.setenv(name, '["-----BEGIN PUBLIC KEY-----"]')

    assert _settings().JWT_PUBLIC_KEYS == ["-----BEGIN PUBLIC KEY-----"]


def _production_with_a_weak_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SECRET_KEY", SECRET_KEY_PLACEHOLDER)


def _must_not_run(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("the process went on starting")


@pytest.mark.asyncio
async def test_api_refuses_to_start_on_a_weak_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_with_a_weak_secret_key(monkeypatch)
    monkeypatch.setattr(main, "init_redis", _must_not_run)

    with pytest.raises(ValueError, match="SECRET_KEY"):
        async with auth_app.router.lifespan_context(auth_app):
            pass


def test_worker_command_exits_before_connecting_when_no_role_is_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(settings, "QUEUE_WORKER_ENABLED", False)
    setup_logging = Mock()
    monkeypatch.setattr(worker, "setup_logging", setup_logging)
    monkeypatch.setattr(worker, "init_redis", _must_not_run)

    auth_worker.main()

    setup_logging.assert_called_once_with()


@pytest.mark.asyncio
async def test_worker_refuses_to_start_on_a_weak_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _production_with_a_weak_secret_key(monkeypatch)
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(worker, "setup_logging", lambda: None)
    monkeypatch.setattr(worker, "init_redis", _must_not_run)

    with pytest.raises(ValueError, match="SECRET_KEY"):
        await worker.create_worker("auth").run()


@pytest.mark.asyncio
async def test_api_refuses_to_start_on_unusable_oauth_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_settings, "MCP_ENABLED", True)
    monkeypatch.setattr(auth_settings, "MCP_OAUTH_ENABLED", True)
    monkeypatch.setattr(auth_settings, "MCP_OAUTH_ISSUER", "https://api.example.com/with/a/path")
    monkeypatch.setattr(main, "init_redis", _must_not_run)
    get_oauth_config.cache_clear()
    try:
        with pytest.raises(ValueError, match="MCP_OAUTH_ISSUER"):
            async with auth_app.router.lifespan_context(auth_app):
                pass
    finally:
        get_oauth_config.cache_clear()
