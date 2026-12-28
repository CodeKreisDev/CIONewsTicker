"""Whitelist and command-dispatch tests without the Telegram network."""

import asyncio
from types import SimpleNamespace

import pytest

from cio_info_agent.interfaces.telegram_bot.handler import erstelle_handler


class Message:
    def __init__(self, text: str) -> None:
        self.text = text
        self.replies = []

    async def reply_text(self, text: str) -> None:
        self.replies.append(text)


def dispatch(chat_id: int, chat_type: str, text: str, callback) -> list[str]:
    message = Message(text)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_message=message,
    )
    asyncio.run(erstelle_handler("123", callback)(update, None))
    return message.replies


def test_unapproved_or_group_chats_are_never_processed() -> None:
    def forbidden(ref):
        raise AssertionError("Should not be called")

    assert dispatch(456, "private", "Deep Dive 1", forbidden) == []
    assert dispatch(123, "group", "Deep Dive 1", forbidden) == []


def test_commands_are_dispatched_and_missing_reference_explained() -> None:
    assert dispatch(123, "private", "Deep Dive 1", lambda ref: f"Antwort {ref}") == ["Antwort 1"]
    assert dispatch(123, "private", "/deepdive@mybot titel", lambda ref: ref) == ["titel"]
    assert "Bitte gib" in dispatch(123, "private", "Deep Dive", lambda ref: ref)[0]


def test_failure_returns_explicit_error_and_long_response_is_bounded() -> None:
    def fail(ref):
        raise RuntimeError("private details")

    assert "technischen Fehlers" in dispatch(123, "private", "Deep Dive 1", fail)[0]
    result = dispatch(123, "private", "Deep Dive 1", lambda ref: "x" * 5000)[0]
    assert len(result) <= 4000
    assert "gekürzt" in result
    result = dispatch(123, "private", "Deep Dive 1", lambda ref: "😀" * 3000)[0]
    assert len(result.encode("utf-16-le")) // 2 <= 4000
    assert "gekürzt" in result


@pytest.mark.parametrize(
    "text",
    [
        "Deep Dive 1", "deep dive: 1", "Deep Dive:1", "Deep-Dive 1", "DeepDive 1", "/deep_dive 1",
        "/deepdive 1", "/deepdive@mybot: 1", "/deep_dive@mybot 1",
    ],
)
def test_command_variants_pass_on_the_reference(text: str) -> None:
    assert dispatch(123, "private", text, lambda ref: f"Antwort {ref}") == ["Antwort 1"]


@pytest.mark.parametrize("text", ["Deep Dive:", "/deep_dive"])
def test_command_without_reference_asks_for_one(text: str) -> None:
    assert "Bitte gib" in dispatch(123, "private", text, lambda ref: ref)[0]


@pytest.mark.parametrize("text", ["/start", "/start@mybot", "Andere Nachricht", "/hilfe", "Deepdiver 1"])
def test_every_other_message_gets_the_help_text(text: str) -> None:
    def forbidden(ref):
        raise AssertionError("Should not be called")

    replies = dispatch(123, "private", text, forbidden)
    assert len(replies) == 1
    assert "Sende „Deep Dive 1“" in replies[0]
