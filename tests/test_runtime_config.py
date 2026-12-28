"""Provider selection and .env loading at the real application entrypoint."""

import os
import sys
from pathlib import Path

import pytest

import cio_info_agent.__main__ as main
from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.llm.anthropic_llm_adapter import AnthropicLLMAdapter
from cio_info_agent.infrastructure.llm.openai_llm_adapter import OpenAILLMAdapter
from cio_info_agent.infrastructure.runtime import Runtime, runtime_aus_umgebung


def test_entrypoint_loads_dotenv_and_respects_existing_environment(tmp_path, monkeypatch) -> None:
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=file-token\nTELEGRAM_CHAT_ID=123\n"
        "ANTHROPIC_API_KEY=file-key\nLLM_MODEL=claude-example\n",
        encoding="utf-8",
    )
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "ANTHROPIC_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
        # Setting it first makes monkeypatch remove what load_dotenv adds.
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "environment-key")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["cionews", "scheduler"])
    captured = []
    monkeypatch.setattr(Runtime, "scheduler_starten", lambda self: captured.append(self))
    main.main()
    runtime = captured[0]
    assert runtime.config.llm_provider == "anthropic"
    assert runtime.config.llm_api_key == "environment-key"
    assert runtime.model == "claude-example"
    assert isinstance(runtime.erstelle_llm(), AnthropicLLMAdapter)


def test_dotenv_values_do_not_leak_into_other_tests() -> None:
    assert os.environ.get("TELEGRAM_BOT_TOKEN") != "file-token"
    assert os.environ.get("LLM_MODEL") != "claude-example"


def test_openai_remains_selectable(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic")
    monkeypatch.setenv("LLM_API_KEY", "openai")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    runtime = runtime_aus_umgebung()
    assert runtime.config.llm_provider == "openai"
    assert runtime.model == "gpt-5.6-luna"
    assert isinstance(runtime.erstelle_llm(), OpenAILLMAdapter)


def test_provider_specific_default_model_and_blank_override(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert runtime_aus_umgebung().model == "claude-haiku-4-5"
    monkeypatch.setenv("LLM_MODEL", " ")
    with pytest.raises(ValueError, match="LLM_MODEL"):
        runtime_aus_umgebung()


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_database_path_falls_back_to_the_default(monkeypatch, blank) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("CIO_DB_PATH", blank)
    assert Path(runtime_aus_umgebung().db_path) == Path("data/cionews.db")
