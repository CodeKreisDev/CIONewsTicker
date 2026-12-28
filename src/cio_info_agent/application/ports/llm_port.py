"""Port for relevance scoring, briefing synthesis and deep dives via an LLM.

Infrastructure provides the concrete provider adapter; the application layer
only ever depends on this Protocol (AD-6), so the LLM provider is swappable
without touching domain or application code.
"""

from __future__ import annotations

from typing import Protocol

from cio_info_agent.application.ports.betroffenheit_ports import Produkt


class LLMNichtErreichbarError(RuntimeError):
    """Raised when the LLM provider could not be reached (network/API error).

    Caught per-Artikel by the orchestrating service (ScoringService), so one
    failed scoring attempt never blocks scoring of the remaining Artikel.
    """


class LLMAntwortUngueltigError(RuntimeError):
    """Raised when the LLM responded, but the answer is incomplete or unusable.

    Handled the same way as LLMNichtErreichbarError by the caller: the
    Artikel in question is simply not scored this run, nothing crashes.
    """


class LLMPort(Protocol):
    """Public-news LLM operations for the CIO persona."""

    def bewerte_relevanz(self, titel: str, beschreibung: str) -> int:
        """Return a relevance score from 1 (irrelevant) to 10 (critical).

        Raises:
            LLMNichtErreichbarError: if the provider could not be reached.
            LLMAntwortUngueltigError: if the response could not be parsed
                into a valid 1-10 integer.
        """
        ...

    def fasse_zusammen(self, titel: str, beschreibung: str) -> tuple[str, str]:
        """Return a category and a German briefing summary of at most 300 characters.

        Longer provider answers are shortened, not rejected.

        Raises:
            LLMNichtErreichbarError: if the provider could not be reached.
            LLMAntwortUngueltigError: if the answer holds no JSON object with both texts.
        """
        ...

    def nenne_betroffene_produkte(
        self, titel: str, beschreibung: str, details: str,
    ) -> list[Produkt]:
        """Return the products that the public article reports a problem for.

        Raises:
            LLMNichtErreichbarError: if the provider could not be reached.
            LLMAntwortUngueltigError: if the answer is no usable JSON.
        """
        ...

    def vertiefe(self, titel: str, text: str) -> str:
        """Return a German deep dive based on the public article text."""
        ...
