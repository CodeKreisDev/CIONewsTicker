"""Orchestrates relevance scoring and filtering across all EINGEGANGEN Artikel.

Per-Artikel resilience (a failed LLM call never blocks the remaining Artikel)
mirrors the per-source resilience in IngestionService — the same robustness
principle (NFR: "Ausfall darf übrige nicht blockieren") applied one layer
further in the pipeline.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass, field

from cio_info_agent.application.ports.artikel_repository_port import ArtikelRepositoryPort
from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
    LLMPort,
)
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.exception.ungueltiger_relevanz_score_error import (
    UngueltigerRelevanzScoreError,
)
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore

LOG = logging.getLogger(__name__)

# After this many consecutive failures to reach the LLM, further calls are
# pointless: they would only block the pipeline until every one times out.
MAX_AUSFAELLE_IN_FOLGE = 5


@dataclass(frozen=True)
class ScoringErgebnis:
    """Outcome of one scoring-and-filtering run."""

    bewertete_artikel: list[Artikel] = field(default_factory=list)
    # Discarded after an evaluation by the LLM, not because of a BSI severity.
    verworfene_artikel: list[Artikel] = field(default_factory=list)
    fehlgeschlagene_artikel: list[Artikel] = field(default_factory=list)
    # The run ended in a lasting outage, so its results are incomplete.
    llm_ausgefallen: bool = False


class ScoringService:
    """Scores every EINGEGANGEN Artikel and filters out non-relevant ones."""

    def __init__(self, llm_port: LLMPort, repository: ArtikelRepositoryPort) -> None:
        self._llm_port = llm_port
        self._repository = repository

    def bewerte_und_filtere_alle(self, ausser: Collection[ArtikelId] = ()) -> ScoringErgebnis:
        """Score and filter every Artikel currently in the EINGEGANGEN state.

        A failed scoring attempt (unreachable LLM or an unparseable
        response) leaves that single Artikel in EINGEGANGEN — it is retried
        on a future run — and does not prevent the remaining Artikel from
        being scored (FR3, FR4). Only a lasting outage ends the run early; the
        remaining Artikel are then reported as failed, too. Critical BSI
        warnings are always relevant and minor ones never; neither needs the LLM.
        The articles named in `ausser` stay EINGEGANGEN and are not part of the result.
        """
        bewertete_artikel: list[Artikel] = []
        verworfene_artikel: list[Artikel] = []
        fehlgeschlagene_artikel: list[Artikel] = []

        eingegangene_artikel: list[Artikel] = []
        for artikel in self._repository.lies_alle_mit_status(ArtikelStatus.EINGEGANGEN):
            if artikel.id in ausser:
                continue
            if artikel.ist_kritische_warnung():
                warnung = artikel.bewerte(RelevanzScore.hoechster())
                self._repository.aktualisiere(warnung)
                bewertete_artikel.append(warnung)
            elif artikel.ist_geringfuegige_warnung():
                self._repository.aktualisiere(
                    artikel.bewerte(RelevanzScore.niedrigster()).verwerfen()
                )
            else:
                eingegangene_artikel.append(artikel)

        fehlerarten: set[tuple[str, str]] = set()
        ausfaelle_in_folge = 0

        for index, artikel in enumerate(eingegangene_artikel):
            if ausfaelle_in_folge == MAX_AUSFAELLE_IN_FOLGE:
                LOG.error("LLM is unavailable; scoring stopped early")
                fehlgeschlagene_artikel.extend(eingegangene_artikel[index:])
                break
            try:
                score_wert = self._llm_port.bewerte_relevanz(artikel.titel, artikel.beschreibung)
                score = RelevanzScore(score_wert)
            except (LLMNichtErreichbarError, LLMAntwortUngueltigError, UngueltigerRelevanzScoreError) as fehler:
                # A defensive catch for UngueltigerRelevanzScoreError: it
                # guards against any LLMPort implementation that fails to
                # validate its own 1-10 range before returning — not just
                # OpenAILLMAdapter, which already validates internally.
                fehlgeschlagene_artikel.append(artikel)
                nicht_erreichbar = isinstance(fehler, LLMNichtErreichbarError)
                ausfaelle_in_folge = ausfaelle_in_folge + 1 if nicht_erreichbar else 0
                fehlerart = (type(fehler).__name__, type(fehler.__cause__).__name__)
                if fehlerart not in fehlerarten:
                    fehlerarten.add(fehlerart)
                    LOG.error("LLM scoring error: %s (cause: %s)", *fehlerart)
                continue

            ausfaelle_in_folge = 0

            bewerteter_artikel = artikel.bewerte(score)

            if score.ist_relevant():
                self._repository.aktualisiere(bewerteter_artikel)
                bewertete_artikel.append(bewerteter_artikel)
            else:
                verworfener_artikel = bewerteter_artikel.verwerfen()
                self._repository.aktualisiere(verworfener_artikel)
                verworfene_artikel.append(verworfener_artikel)

        return ScoringErgebnis(
            bewertete_artikel=bewertete_artikel,
            verworfene_artikel=verworfene_artikel,
            fehlgeschlagene_artikel=fehlgeschlagene_artikel,
            llm_ausgefallen=ausfaelle_in_folge == MAX_AUSFAELLE_IN_FOLGE,
        )
