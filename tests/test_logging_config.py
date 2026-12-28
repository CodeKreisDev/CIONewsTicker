"""Tests for the JSON log format: diagnosable failures without secrets."""

from __future__ import annotations

import json
import logging
import sys

import pytest

from cio_info_agent.application.ports.llm_port import LLMNichtErreichbarError
from cio_info_agent.infrastructure.logging_config import JsonFormatter, configure_logging


@pytest.fixture
def restore_logging():
    loggers = [logging.getLogger(name) for name in ("", "httpx", "httpx2")]
    levels = [logger.level for logger in loggers]
    handlers = list(loggers[0].handlers)
    yield
    loggers[0].handlers[:] = handlers
    for logger, level in zip(loggers, levels):
        logger.setLevel(level)


def _record(exc_info) -> logging.LogRecord:
    return logging.LogRecord("test", logging.ERROR, __file__, 1, "Job failed", None, exc_info)


def test_exception_is_logged_with_cause_types_and_location_but_without_message() -> None:
    def rufe_api_auf() -> None:
        try:
            raise ConnectionError("secret-token in url")
        except ConnectionError as exc:
            raise LLMNichtErreichbarError("secret-key rejected") from exc

    try:
        rufe_api_auf()
    except LLMNichtErreichbarError:
        ausgabe = JsonFormatter().format(_record(sys.exc_info()))

    daten = json.loads(ausgabe)
    assert daten["exception_type"] == "LLMNichtErreichbarError"
    assert daten["exception_causes"] == ["ConnectionError"]
    assert daten["exception_location"].startswith("test_logging_config.py:")
    assert daten["exception_location"].endswith(" in rufe_api_auf")
    assert "secret" not in ausgabe


@pytest.mark.parametrize("exc_info", [None, (None, None, None)])
def test_record_without_exception_is_formatted(exc_info) -> None:
    daten = json.loads(JsonFormatter().format(_record(exc_info)))
    assert daten["message"] == "Job failed"
    assert "exception_type" not in daten


def test_exception_without_traceback_and_with_cyclic_causes_is_formatted() -> None:
    first, second = ValueError("a"), KeyError("b")
    first.__cause__, second.__cause__ = second, first
    daten = json.loads(JsonFormatter().format(_record((ValueError, first, None))))
    assert daten["exception_causes"] == ["KeyError"]
    assert "exception_location" not in daten


@pytest.mark.parametrize("name", ["httpx", "httpx2"])
def test_http_client_request_logs_never_reach_the_output(restore_logging, capsys, name) -> None:
    configure_logging()
    logging.getLogger(name).info("POST https://api.telegram.org/botSECRET/sendMessage")
    logging.getLogger("cio_info_agent.test").info("visible")
    ausgabe = capsys.readouterr().err
    assert "visible" in ausgabe
    assert "SECRET" not in ausgabe
