"""Shared fixtures: no test may contact Telegram."""

import pytest

from cio_info_agent.infrastructure.runtime import Runtime

ECHTE_TELEGRAM_PRUEFUNG = Runtime._telegram_erreichbar


@pytest.fixture(autouse=True)
def telegram_gilt_als_erreichbar(monkeypatch) -> None:
    monkeypatch.setattr(Runtime, "_telegram_erreichbar", lambda self: True)


@pytest.fixture
def echte_telegram_pruefung(telegram_gilt_als_erreichbar, monkeypatch) -> None:
    """Use the real check, for tests that replace the bot or its transport."""
    monkeypatch.setattr(Runtime, "_telegram_erreichbar", ECHTE_TELEGRAM_PRUEFUNG)
