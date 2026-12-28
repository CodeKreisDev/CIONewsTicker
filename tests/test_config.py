"""Tests for AppConfig: fail-fast behavior on missing required environment variables."""

from __future__ import annotations

import pytest

from cio_info_agent.infrastructure.config import AppConfig, MissingConfigError

REQUIRED_ENV_VARS = {
    "TELEGRAM_BOT_TOKEN": "dummy-token",
    "TELEGRAM_CHAT_ID": "123456",
    "LLM_API_KEY": "dummy-key",
}


def _set_all_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    for name, value in REQUIRED_ENV_VARS.items():
        monkeypatch.setenv(name, value)


def test_from_env_succeeds_when_all_required_vars_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_all_env(monkeypatch)

    config = AppConfig.from_env()

    assert config.telegram_bot_token == "dummy-token"
    assert config.telegram_chat_id == "123456"
    assert config.llm_api_key == "dummy-key"


@pytest.mark.parametrize("missing_var", sorted(REQUIRED_ENV_VARS))
def test_from_env_raises_clear_exception_when_required_var_is_missing(
    monkeypatch: pytest.MonkeyPatch, missing_var: str
) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.delenv(missing_var, raising=False)

    with pytest.raises(MissingConfigError) as excinfo:
        AppConfig.from_env()

    assert missing_var in str(excinfo.value)


@pytest.mark.parametrize("missing_var", sorted(REQUIRED_ENV_VARS))
def test_from_env_raises_clear_exception_when_required_var_is_empty_string(
    monkeypatch: pytest.MonkeyPatch, missing_var: str
) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv(missing_var, "")

    with pytest.raises(MissingConfigError) as excinfo:
        AppConfig.from_env()

    assert missing_var in str(excinfo.value)


@pytest.mark.parametrize("missing_var", sorted(REQUIRED_ENV_VARS))
def test_from_env_raises_clear_exception_when_required_var_is_whitespace_only(
    monkeypatch: pytest.MonkeyPatch, missing_var: str
) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv(missing_var, "   ")

    with pytest.raises(MissingConfigError) as excinfo:
        AppConfig.from_env()

    assert missing_var in str(excinfo.value)


def test_repr_never_exposes_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_all_env(monkeypatch)

    config = AppConfig.from_env()

    rendered = repr(config)
    assert "dummy-token" not in rendered
    assert "dummy-key" not in rendered


@pytest.mark.parametrize("value", ["not-a-chat-id", "-123", "0", "１２３"])
def test_from_env_rejects_non_private_chat_id(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", value)
    with pytest.raises(ValueError, match="TELEGRAM_CHAT_ID"):
        AppConfig.from_env()


def test_anthropic_key_selects_anthropic_even_when_openai_key_is_present(monkeypatch) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-anthropic-key")
    config = AppConfig.from_env()
    assert config.llm_provider == "anthropic"
    assert config.llm_api_key == "dummy-anthropic-key"
    assert "dummy-anthropic-key" not in repr(config)


def test_explicit_openai_provider_preserves_existing_configuration(monkeypatch) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert AppConfig.from_env().llm_api_key == "dummy-key"


def test_explicit_anthropic_requires_its_key(monkeypatch) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    with pytest.raises(MissingConfigError, match="ANTHROPIC_API_KEY"):
        AppConfig.from_env()


def test_unknown_provider_is_rejected(monkeypatch) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "invalid")
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        AppConfig.from_env()


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "LLM_PROVIDER"])
@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_optional_values_count_as_not_set(monkeypatch, name, blank) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv(name, blank)
    config = AppConfig.from_env()
    assert config.llm_provider == "openai"
    assert config.llm_api_key == "dummy-key"


def test_blank_provider_still_selects_anthropic_by_its_key(monkeypatch) -> None:
    _set_all_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", " ")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-anthropic-key")
    assert AppConfig.from_env().llm_provider == "anthropic"
