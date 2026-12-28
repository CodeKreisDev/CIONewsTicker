"""Tests for OpenAILLMAdapter against a fully mocked OpenAI client (no network)."""

from __future__ import annotations

import json

import httpx2
import openai
import pytest

from cio_info_agent.application.ports.llm_port import LLMAntwortUngueltigError, LLMNichtErreichbarError
from cio_info_agent.infrastructure.llm.openai_llm_adapter import OpenAILLMAdapter


class _FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChoice:
    def __init__(self, content: str, finish_reason: str) -> None:
        self.message = _FakeMessage(content)
        self.finish_reason = finish_reason


class _FakeResponse:
    def __init__(self, content: str, leere_choices: bool = False, finish_reason: str = "stop") -> None:
        self.choices = [] if leere_choices else [_FakeChoice(content, finish_reason)]


class _FakeCompletions:
    def __init__(
        self,
        content: str | None = None,
        exception: Exception | None = None,
        leere_choices: bool = False,
        finish_reason: str = "stop",
    ) -> None:
        self._content = content
        self._exception = exception
        self._leere_choices = leere_choices
        self._finish_reason = finish_reason
        self.letzter_aufruf: dict | None = None

    def create(self, model: str, messages: list[dict], max_completion_tokens: int) -> _FakeResponse:
        self.letzter_aufruf = {
            "model": model, "messages": messages, "max_completion_tokens": max_completion_tokens,
        }
        if self._exception is not None:
            raise self._exception
        return _FakeResponse(
            self._content or "", leere_choices=self._leere_choices, finish_reason=self._finish_reason,
        )


class _FakeChat:
    def __init__(self, completions: _FakeCompletions) -> None:
        self.completions = completions


class _FakeClient:
    def __init__(
        self,
        content: str | None = None,
        exception: Exception | None = None,
        leere_choices: bool = False,
        finish_reason: str = "stop",
    ) -> None:
        self.completions = _FakeCompletions(
            content=content, exception=exception, leere_choices=leere_choices, finish_reason=finish_reason,
        )
        self.chat = _FakeChat(self.completions)


def test_bewerte_relevanz_parses_plain_number() -> None:
    client = _FakeClient(content="8")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    assert adapter.bewerte_relevanz("Title", "Description") == 8


def test_bewerte_relevanz_parses_number_with_surrounding_text() -> None:
    client = _FakeClient(content="Score: 8/10")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    assert adapter.bewerte_relevanz("Title", "Description") == 8


def test_bewerte_relevanz_raises_when_response_has_no_number() -> None:
    client = _FakeClient(content="I cannot determine a score.")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    with pytest.raises(LLMAntwortUngueltigError):
        adapter.bewerte_relevanz("Title", "Description")


def test_bewerte_relevanz_raises_when_score_out_of_range() -> None:
    client = _FakeClient(content="15")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    with pytest.raises(LLMAntwortUngueltigError):
        adapter.bewerte_relevanz("Title", "Description")


def test_bewerte_relevanz_wraps_openai_errors() -> None:
    client = _FakeClient(exception=openai.APIConnectionError(request=None))
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    with pytest.raises(LLMNichtErreichbarError):
        adapter.bewerte_relevanz("Title", "Description")


def test_bewerte_relevanz_sends_title_and_description_to_the_model() -> None:
    client = _FakeClient(content="5")
    adapter = OpenAILLMAdapter(api_key="unused", modell="custom-model", client=client)

    adapter.bewerte_relevanz("My Title", "My Description")

    aufruf = client.completions.letzter_aufruf
    assert aufruf is not None
    assert aufruf["model"] == "custom-model"
    gesendeter_text = " ".join(m["content"] for m in aufruf["messages"])
    assert "My Title" in gesendeter_text
    assert "My Description" in gesendeter_text


def test_bewerte_relevanz_raises_on_empty_choices() -> None:
    client = _FakeClient(leere_choices=True)
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    with pytest.raises(LLMAntwortUngueltigError):
        adapter.bewerte_relevanz("Title", "Description")


def test_bewerte_relevanz_rejects_decimal_response() -> None:
    client = _FakeClient(content="7.5")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    with pytest.raises(LLMAntwortUngueltigError):
        adapter.bewerte_relevanz("Title", "Description")


def test_bewerte_relevanz_extracts_the_x_of_10_score_not_an_unrelated_digit() -> None:
    # Regression test: an embedded unrelated digit (here, in "GPT-4") must
    # not be mistaken for the actual score when an explicit "X/10" is present.
    client = _FakeClient(content="GPT-4 rates this 9/10")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    assert adapter.bewerte_relevanz("Title", "Description") == 9


def test_fasse_zusammen_parses_expected_json() -> None:
    client = _FakeClient(content='{"kategorie":"Enterprise IT & Cyber","zusammenfassung":"Wichtig."}')
    adapter = OpenAILLMAdapter(api_key="unused", client=client)
    assert adapter.fasse_zusammen("Titel", "Beschreibung") == ("Enterprise IT & Cyber", "Wichtig.")
    assert "Beschreibung" in client.completions.letzter_aufruf["messages"][1]["content"]


@pytest.mark.parametrize("response", ["not-json", "[]", '{"kategorie": 2}', '{"kategorie":"x","zusammenfassung":123}'])
def test_fasse_zusammen_rejects_bad_json(response: str) -> None:
    adapter = OpenAILLMAdapter(api_key="unused", client=_FakeClient(content=response))
    with pytest.raises(LLMAntwortUngueltigError):
        adapter.fasse_zusammen("Titel", "Beschreibung")


def test_deep_dive_passes_public_source_to_llm() -> None:
    client = _FakeClient(content="Vertiefung")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)
    assert adapter.vertiefe("Titel", "Öffentlicher Quelltext") == "Vertiefung"
    assert "Öffentlicher Quelltext" in client.completions.letzter_aufruf["messages"][1]["content"]


@pytest.mark.parametrize("finish_reason", ["length", "content_filter"])
def test_incomplete_response_is_rejected(finish_reason: str) -> None:
    client = _FakeClient(content="Abgebrochene Vertief", finish_reason=finish_reason)
    with pytest.raises(LLMAntwortUngueltigError):
        OpenAILLMAdapter(api_key="unused", client=client).vertiefe("Titel", "Text")


def test_deep_dive_gets_a_larger_output_limit_than_scoring() -> None:
    client = _FakeClient(content="8")
    adapter = OpenAILLMAdapter(api_key="unused", client=client)

    adapter.bewerte_relevanz("Titel", "Text")
    limit_scoring = client.completions.letzter_aufruf["max_completion_tokens"]
    adapter.vertiefe("Titel", "Text")
    limit_deep_dive = client.completions.letzter_aufruf["max_completion_tokens"]

    assert limit_scoring > 1024  # reasoning tokens count against the limit as well
    assert limit_deep_dive - limit_scoring == 3000 - 1024


def test_default_client_allows_time_for_long_answers() -> None:
    client = OpenAILLMAdapter(api_key="unused")._client
    try:
        assert client.timeout == 60
        assert client.max_retries == 1
    finally:
        client.close()


def test_real_sdk_sends_default_model_and_token_limit_through_mock_transport() -> None:
    anfragen: list[dict] = []

    def handle(request):
        assert request.url.path == "/v1/chat/completions"
        anfragen.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-5.6-luna",
                "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "8"}},
                ],
            },
        )

    with httpx2.Client(transport=httpx2.MockTransport(handle)) as http:
        client = openai.OpenAI(api_key="test-key", http_client=http)
        assert OpenAILLMAdapter("unused", client=client).bewerte_relevanz("Titel", "Text") == 8

    assert anfragen[0]["model"] == "gpt-5.6-luna"
    assert anfragen[0]["max_completion_tokens"] > 1024
    assert "max_tokens" not in anfragen[0]
