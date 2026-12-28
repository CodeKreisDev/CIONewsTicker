"""Anthropic adapter tests with an isolated fake SDK client."""

from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from cio_info_agent.application.ports.llm_port import LLMAntwortUngueltigError, LLMNichtErreichbarError
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.briefing.briefing import BriefingPosition, Kategorie
from cio_info_agent.infrastructure.llm.anthropic_llm_adapter import AnthropicLLMAdapter


class FakeMessages:
    def __init__(self, text: str, reason: str = "end_turn", error: Exception | None = None):
        self.text = text
        self.reason = reason
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(
            stop_reason=self.reason,
            content=[SimpleNamespace(type="text", text=self.text)],
        )


def adapter(text: str, reason: str = "end_turn", error: Exception | None = None):
    messages = FakeMessages(text, reason, error)
    return AnthropicLLMAdapter("unused", client=SimpleNamespace(messages=messages)), messages


def test_scoring_uses_messages_api_with_bounded_input() -> None:
    llm, messages = adapter("8")
    assert llm.bewerte_relevanz("Titel", "Beschreibung") == 8
    call = messages.calls[0]
    assert call["model"] == "claude-haiku-4-5"
    assert call["max_tokens"] == 1024
    assert call["messages"] == [{"role": "user", "content": "Title: Titel\nDescription: Beschreibung"}]
    assert "CIO" in call["system"]


def test_synthesis_and_deep_dive_use_same_adapter() -> None:
    llm, _ = adapter('{"kategorie":"Real Estate & ESG","zusammenfassung":"Relevant."}')
    assert llm.fasse_zusammen("Titel", "News") == ("Real Estate & ESG", "Relevant.")
    llm, messages = adapter("Vertiefung")
    assert llm.vertiefe("Titel", "Öffentlicher Text") == "Vertiefung"
    assert "Öffentlicher Text" in messages.calls[0]["messages"][0]["content"]
    assert messages.calls[0]["max_tokens"] >= 3000


@pytest.mark.parametrize(("text", "reason"), [("", "end_turn"), ("8", "max_tokens"), ("8", "refusal")])
def test_incomplete_or_empty_response_is_rejected(text, reason) -> None:
    llm, _ = adapter(text, reason)
    with pytest.raises(LLMAntwortUngueltigError):
        llm.bewerte_relevanz("Titel", "Text")


def test_provider_error_is_translated_without_leaking_details() -> None:
    error = anthropic.APIConnectionError(request=None, message="secret-detail")
    llm, _ = adapter("", error=error)
    with pytest.raises(LLMNichtErreichbarError) as exc:
        llm.vertiefe("Titel", "Text")
    assert "secret-detail" not in str(exc.value)


def test_real_sdk_sends_expected_message_through_mock_transport() -> None:
    def handle(request):
        assert request.url.path == "/v1/messages"
        assert request.headers["authorization"] == "Bearer test-key"
        assert request.headers["anthropic-version"]
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-4-5",
                "content": [{"type": "text", "text": "8"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        )

    with httpx2.Client(transport=httpx2.MockTransport(handle)) as http:
        client = anthropic.Anthropic(api_key="test-key", http_client=http)
        assert AnthropicLLMAdapter("unused", client=client).bewerte_relevanz("Titel", "Text") == 8


@pytest.mark.parametrize(
    "antwort",
    [
        '```json\n{"kategorie":"Real Estate & ESG","zusammenfassung":"Relevant."}\n```',
        'Hier ist das Ergebnis:\n{"kategorie":"Real Estate & ESG","zusammenfassung":"Relevant."}',
        '{"kategorie":"Real Estate & ESG","zusammenfassung":"Relevant."}\nHinweis: {geprüft}',
    ],
)
def test_summary_json_is_found_inside_fences_and_prose(antwort: str) -> None:
    llm, _ = adapter(antwort)
    assert llm.fasse_zusammen("Titel", "News") == ("Real Estate & ESG", "Relevant.")


def test_prompt_states_the_summary_limit() -> None:
    llm, messages = adapter('{"kategorie":"Real Estate & ESG","zusammenfassung":"Relevant."}')
    llm.fasse_zusammen("Titel", "News")
    assert "höchstens 300 Zeichen" in messages.calls[0]["system"]


def test_summary_of_exactly_300_characters_is_unchanged() -> None:
    text = "x" * 300
    llm, _ = adapter('{"kategorie":"Real Estate & ESG","zusammenfassung":"' + text + '"}')
    assert llm.fasse_zusammen("Titel", "News")[1] == text


@pytest.mark.parametrize("text", ["x" * 301, "x" * 401, "😀" * 301])
def test_long_summary_is_shortened_to_a_valid_briefing_text(text: str) -> None:
    llm, _ = adapter('{"kategorie":"Real Estate & ESG","zusammenfassung":"' + text + '"}')
    zusammenfassung = llm.fasse_zusammen("Titel", "News")[1]
    assert len(zusammenfassung) <= 300
    assert zusammenfassung.endswith("…")
    BriefingPosition(ArtikelId("a" * 64), Kategorie.REAL_ESTATE_ESG, zusammenfassung)


@pytest.mark.parametrize(
    ("antwort", "erwartet"),
    [
        ("8.", 8),
        ("Score: 8.", 8),
        ("10.", 10),
        ("On a scale of 1 to 10: 9", 9),
        ("Auf einer Skala von 1 bis 10: 9", 9),
        ("Scale 1-10. Score 9", 9),
        ("On a scale of 1 to 10: 9/10", 9),
    ],
)
def test_score_with_full_stop_or_named_scale_is_understood(antwort: str, erwartet: int) -> None:
    llm, _ = adapter(antwort)
    assert llm.bewerte_relevanz("Titel", "Text") == erwartet


@pytest.mark.parametrize("antwort", ["7.5", "15.", "On a scale of 1 to 10"])
def test_decimal_out_of_range_or_missing_score_is_rejected(antwort: str) -> None:
    llm, _ = adapter(antwort)
    with pytest.raises(LLMAntwortUngueltigError):
        llm.bewerte_relevanz("Titel", "Text")


def test_prompts_reject_advertising_and_markdown() -> None:
    llm, messages = adapter("8")
    llm.bewerte_relevanz("Titel", "Beschreibung")
    llm.vertiefe("Titel", "Text")
    assert "advertising" in messages.calls[0]["system"]
    assert "ohne Markdown" in messages.calls[1]["system"]
