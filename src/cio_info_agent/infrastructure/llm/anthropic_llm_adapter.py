"""Anthropic Messages API implementation of the application's LLM port."""

from __future__ import annotations

import anthropic
from anthropic import Anthropic

from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
)
from cio_info_agent.infrastructure.llm.llm_common import STANDARD_MAX_TOKENS, LLMAdapterBase


class AnthropicLLMAdapter(LLMAdapterBase):
    def __init__(
        self, api_key: str, modell: str = "claude-haiku-4-5",
        client: Anthropic | None = None,
    ) -> None:
        self._modell = modell
        self._client = client if client is not None else Anthropic(api_key=api_key, timeout=30, max_retries=1)

    def _text(self, system: str, text: str, max_tokens: int = STANDARD_MAX_TOKENS) -> str:
        try:
            antwort = self._client.messages.create(
                model=self._modell,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": text}],
            )
        except anthropic.APIError as exc:
            raise LLMNichtErreichbarError("Anthropic request failed.") from exc
        if antwort.stop_reason != "end_turn":
            raise LLMAntwortUngueltigError("Anthropic response was incomplete.")
        textteile = [
            block.text for block in antwort.content
            if block.type == "text"
        ]
        ergebnis = "\n".join(textteile).strip()
        if not ergebnis:
            raise LLMAntwortUngueltigError("Anthropic response was empty.")
        return ergebnis
