"""LLM adapter for OpenAI chat completions."""

from __future__ import annotations

import openai
from openai import OpenAI

from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
)
from cio_info_agent.infrastructure.llm.llm_common import STANDARD_MAX_TOKENS, LLMAdapterBase

# max_completion_tokens also counts invisible reasoning tokens. Without this
# reserve, reasoning alone could use up the limit and truncate the answer.
_REASONING_RESERVE_TOKENS = 4096


class OpenAILLMAdapter(LLMAdapterBase):
    def __init__(self, api_key: str, modell: str = "gpt-5.6-luna", client: OpenAI | None = None) -> None:
        self._modell = modell
        self._client = client if client is not None else OpenAI(api_key=api_key, timeout=60, max_retries=1)

    def _text(self, system: str, text: str, max_tokens: int = STANDARD_MAX_TOKENS) -> str:
        try:
            antwort = self._client.chat.completions.create(
                model=self._modell,
                max_completion_tokens=max_tokens + _REASONING_RESERVE_TOKENS,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": text},
                ],
            )
        except openai.OpenAIError as exc:
            raise LLMNichtErreichbarError("LLM request failed.") from exc
        if not antwort.choices:
            raise LLMAntwortUngueltigError("LLM response was empty.")
        auswahl = antwort.choices[0]
        if auswahl.finish_reason != "stop":
            raise LLMAntwortUngueltigError("LLM response was incomplete.")
        if not auswahl.message.content:
            raise LLMAntwortUngueltigError("LLM response was empty.")
        return auswahl.message.content.strip()
