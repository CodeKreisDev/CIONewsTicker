"""Create a briefing from scored articles without coupling it to a transport."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from cio_info_agent.application.ports.llm_port import LLMPort
from cio_info_agent.application.services.briefing_auswahl import waehle_briefing_artikel
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.link import ist_gueltiger_artikel_link
from cio_info_agent.domain.briefing.briefing import Kategorie

KATEGORIEN = tuple(k.value for k in Kategorie)


@dataclass(frozen=True)
class BriefingEintrag:
    artikel: Artikel
    kategorie: str
    zusammenfassung: str


class BriefingRepositoryPort(Protocol):
    def existiert_fuer_datum(self, datum: date) -> bool: ...

    def kandidaten(self) -> list[Artikel]: ...

    def erstelle(
        self, datum: date, eintraege: list[BriefingEintrag],
        nicht_ausgewaehlt: tuple[Artikel, ...], leertext: str,
    ) -> None: ...


class BriefingService:
    def __init__(self, repository: BriefingRepositoryPort, llm: LLMPort) -> None:
        self._repository = repository
        self._llm = llm

    def erstelle(
        self, datum: date, alle_quellen_ausgefallen: bool = False, hinweis: str = "",
    ) -> bool:
        """Create at most one briefing per date; leave candidates intact on error."""
        if self._repository.existiert_fuer_datum(datum):
            return False
        auswahl = waehle_briefing_artikel(self._repository.kandidaten())
        eintraege: list[BriefingEintrag] = []
        for artikel in auswahl.ausgewaehlt:
            if artikel.status != ArtikelStatus.IM_BRIEFING:
                raise ValueError("Selected article has an invalid state.")
            if not ist_gueltiger_artikel_link(artikel.link):
                raise ValueError("Selected article has an invalid URL.")
            kategorie, zusammenfassung = self._llm.fasse_zusammen(
                artikel.titel, artikel.beschreibung
            )
            if kategorie not in KATEGORIEN or not zusammenfassung.strip():
                raise ValueError("LLM returned an invalid briefing entry.")
            eintraege.append(BriefingEintrag(artikel, kategorie, zusammenfassung.strip()))
        leertext = (
            "Kein relevantes Briefing heute. Hinweis: Alle Nachrichtenquellen waren nicht erreichbar."
            if alle_quellen_ausgefallen
            else "Kein relevantes Briefing heute. Die verfügbaren Nachrichtenquellen wurden geprüft."
        )
        if eintraege:
            leertext = hinweis
        elif hinweis:
            leertext += f" {hinweis}"
        self._repository.erstelle(datum, eintraege, auswahl.nicht_ausgewaehlt, leertext)
        return True
