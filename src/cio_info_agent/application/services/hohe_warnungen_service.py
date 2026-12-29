"""Find the high-severity BSI advisories that concern the scanned repository.

The BSI publishes up to a hundred of them a day, so most never reach the
briefing. Those that concern a component in use must not get lost, whatever the
LLM thinks of their general relevance.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from cio_info_agent.application.ports.llm_port import LLMNichtErreichbarError
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.betroffenheit.betroffenheit import Betroffenheit

LOG = logging.getLogger(__name__)
# Applies to advisories that were already sorted out before the scan was set up.
_MAX_ALTER_AUSSORTIERTE = timedelta(days=7)


class AbgleichPort(Protocol):
    def pruefe_einzeln(
        self, artikel: Sequence[Artikel],
    ) -> Iterator[tuple[Artikel, Betroffenheit]]:
        """Yield the result of every article that could be compared.

        Raises:
            LLMNichtErreichbarError: at the end, if the LLM answered no request at all.
        """
        ...


@dataclass(frozen=True)
class Abgleich:
    # Neither scored nor selected, so that the next run can compare them.
    ausstehend: frozenset[ArtikelId] = frozenset()
    llm_ausgefallen: bool = False


class HoheWarnungenRepositoryPort(Protocol):
    def nicht_abgeglichene_warnungen(self, aussortierte_seit: datetime) -> list[Artikel]:
        """Return the unreported BSI advisories without a stored result.

        Those already discarded or not selected only count if received since then.
        """
        ...

    def speichere_abgleich(self, artikel: Artikel, ergebnis: Betroffenheit) -> None:
        """Store the result together with the state of the article."""
        ...

    def stelle_zurueck(self, artikel: Artikel) -> None:
        """Store that the article is open again."""
        ...


class HoheWarnungenService:
    def __init__(self, repository: HoheWarnungenRepositoryPort, scan: AbgleichPort) -> None:
        self._repository = repository
        self._scan = scan

    def gleiche_ab(self, jetzt: datetime) -> Abgleich:
        """Compare every new advisory once; the others stay open without a time limit."""
        offen = {
            a.id: a for a in self._repository.nicht_abgeglichene_warnungen(
                jetzt - _MAX_ALTER_AUSSORTIERTE,
            ) if a.ist_hohe_warnung()
        }
        ausstehend = dict(offen)
        llm_ausgefallen = False
        try:
            for artikel, ergebnis in self._scan.pruefe_einzeln(list(offen.values())):
                if self._speichere(artikel, ergebnis):
                    del ausstehend[artikel.id]
        except LLMNichtErreichbarError:
            llm_ausgefallen = True
        for artikel in ausstehend.values():
            if artikel.status != ArtikelStatus.EINGEGANGEN:
                self._repository.stelle_zurueck(artikel.zurueckstellen())
        return Abgleich(frozenset(ausstehend), llm_ausgefallen)

    def _speichere(self, artikel: Artikel, ergebnis: Betroffenheit) -> bool:
        if ergebnis.nutzt_komponente():
            artikel = artikel.vorrangig_einstufen()
        try:
            self._repository.speichere_abgleich(artikel, ergebnis)
        except Exception:
            LOG.exception("The result of a comparison could not be stored")
            return False
        return True
