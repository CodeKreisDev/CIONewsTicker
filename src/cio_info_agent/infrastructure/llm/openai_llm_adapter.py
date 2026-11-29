"""LLM adapter for OpenAI chat completions."""

from __future__ import annotations

import openai
from openai import OpenAI

from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
)
from cio_info_agent.infrastructure.llm.llm_common import LLMAdapterBase


class OpenAILLMAdapter(LLMAdapterBase):
    def __init__(self, api_key: str, modell: str = "gpt-4o-mini", client: OpenAI | None = None) -> None:
        self._modell = modell
        self._client = client if client is not None else OpenAI(api_key=api_key, timeout=10)

    def _text(self, system: str, text: str) -> str:
        try:
            antwort = self._client.chat.completions.create(
                model=self._modell,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": text},
                ],
            )
        except openai.OpenAIError as exc:
            raise LLMNichtErreichbarError("LLM request failed.") from exc
        if not antwort.choices or not antwort.choices[0].message.content:
            raise LLMAntwortUngueltigError("LLM response was empty.")
        return antwort.choices[0].message.content.strip()
