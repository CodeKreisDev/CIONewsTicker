"""Create a briefing from scored articles without coupling it to a transport."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
    LLMPort,
)
from cio_info_agent.application.services.briefing_auswahl import rangiere_kandidaten
from cio_info_agent.application.services.briefing_format import sichtbarer_titel
from cio_info_agent.application.services.scoring_service import MAX_AUSFAELLE_IN_FOLGE
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.link import ist_gueltiger_artikel_link
from cio_info_agent.domain.briefing.briefing import MAX_ARTIKEL, BriefingPosition, Kategorie

LOG = logging.getLogger(__name__)

_QUELLEN_GEPRUEFT = "Die verfügbaren Nachrichtenquellen wurden geprüft."
_ALLE_QUELLEN_AUSGEFALLEN = "Hinweis: Alle Nachrichtenquellen waren nicht erreichbar."
_MAX_ZEICHEN_UEBERSPRUNGENE = 1200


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
    ) -> bool:
        """Store the briefing; return False if one already exists for the date."""
        ...


class BriefingService:
    def __init__(self, repository: BriefingRepositoryPort, llm: LLMPort) -> None:
        self._repository = repository
        self._llm = llm

    def erstelle(
        self, datum: date, alle_quellen_ausgefallen: bool = False, hinweis: str = "",
        letzter_versuch: bool = True,
    ) -> bool:
        """Create at most one briefing per date; return False if none was stored.

        An article without a usable summary is replaced by the next-ranked one.
        If the briefing names it with its link, it counts as reported and is no
        longer a candidate. If the LLM was unreachable and slots stay free, only
        the last attempt stores the incomplete briefing.

        Raises:
            RuntimeError: if the LLM was unreachable and nothing could be summarised
                in the last attempt.
        """
        if self._repository.existiert_fuer_datum(datum):
            return False
        kandidaten = rangiere_kandidaten(self._repository.kandidaten())
        eintraege, uebersprungen, llm_ausgefallen = self._fasse_beste_zusammen(kandidaten)
        if llm_ausgefallen and len(eintraege) < MAX_ARTIKEL and not letzter_versuch:
            LOG.error("LLM was unavailable during synthesis; the preparation will be repeated")
            return False
        if llm_ausgefallen and not eintraege:
            raise RuntimeError("No briefing candidate could be summarised.")

        behandelt = {e.artikel.id for e in eintraege} | {a.id for a in uebersprungen}
        uebrige = [a for a in kandidaten if a.id not in behandelt]
        # After an LLM outage the briefing has free slots: the remaining
        # candidates were never considered and must stay available.
        nicht_ausgewaehlt = uebrige if len(eintraege) == MAX_ARTIKEL else []
        hinweis_uebersprungen, genannt = _hinweis_uebersprungen(uebersprungen)
        hinweise = [
            _ALLE_QUELLEN_AUSGEFALLEN if alle_quellen_ausgefallen else "",
            hinweis,
            hinweis_uebersprungen,
            _hinweis_weitere(len(uebrige)),
        ]
        if not kandidaten:
            quellen_geprueft = "" if alle_quellen_ausgefallen else _QUELLEN_GEPRUEFT
            hinweise = ["Kein relevantes Briefing heute.", quellen_geprueft, *hinweise]
        text = ("\n" if kandidaten else " ").join(h for h in hinweise if h)
        erledigt = tuple(a.nicht_auswaehlen() for a in [*nicht_ausgewaehlt, *genannt])
        return self._repository.erstelle(datum, eintraege, erledigt, text)

    def _fasse_beste_zusammen(
        self, kandidaten: list[Artikel],
    ) -> tuple[list[BriefingEintrag], list[Artikel], bool]:
        """Return the entries, the skipped articles and whether the LLM was unreachable."""
        eintraege: list[BriefingEintrag] = []
        uebersprungen: list[Artikel] = []
        ausfaelle_in_folge = 0
        llm_ausgefallen = False
        for artikel in kandidaten:
            if len(eintraege) == MAX_ARTIKEL or ausfaelle_in_folge == MAX_AUSFAELLE_IN_FOLGE:
                break
            try:
                eintraege.append(self._fasse_zusammen(artikel))
                ausfaelle_in_folge = 0
            except (LLMNichtErreichbarError, LLMAntwortUngueltigError, ValueError) as fehler:
                LOG.warning(
                    "Skipping article %s without a usable summary: %s (cause: %s)",
                    artikel.id.wert, type(fehler).__name__, type(fehler.__cause__).__name__,
                )
                uebersprungen.append(artikel)
                nicht_erreichbar = isinstance(fehler, LLMNichtErreichbarError)
                ausfaelle_in_folge = ausfaelle_in_folge + 1 if nicht_erreichbar else 0
                llm_ausgefallen = llm_ausgefallen or nicht_erreichbar
        return eintraege, uebersprungen, llm_ausgefallen

    def _fasse_zusammen(self, artikel: Artikel) -> BriefingEintrag:
        if not ist_gueltiger_artikel_link(artikel.link):
            raise ValueError("Selected article has an invalid URL.")
        kategorie, zusammenfassung = self._llm.fasse_zusammen(artikel.titel, artikel.beschreibung)
        position = BriefingPosition(artikel.id, Kategorie(kategorie), zusammenfassung.strip())
        return BriefingEintrag(
            artikel.ins_briefing_aufnehmen(), position.kategorie.value, position.zusammenfassung,
        )


def _hinweis_uebersprungen(uebersprungen: list[Artikel]) -> tuple[str, list[Artikel]]:
    """Return a hint about the skipped articles and those it names with their link.

    The hint is bounded so that the message still fits into Telegram; the
    remaining articles are only counted.
    """
    if not uebersprungen:
        return "", []
    zeilen: list[str] = []
    frei = _MAX_ZEICHEN_UEBERSPRUNGENE
    for artikel in uebersprungen:
        zeile = f"– {sichtbarer_titel(artikel.titel)}: {artikel.link}"
        frei -= len(zeile.encode("utf-16-le")) // 2
        if frei < 0:
            break
        zeilen.append(zeile)
    genannt = uebersprungen[:len(zeilen)]
    if len(genannt) < len(uebersprungen):
        zeilen.append(f"– und {len(uebersprungen) - len(genannt)} weitere")
    text = "\n".join(["Hinweis: Für folgende Artikel fehlt eine Zusammenfassung:", *zeilen])
    return text, genannt


def _hinweis_weitere(anzahl: int) -> str:
    if anzahl == 0:
        return ""
    if anzahl == 1:
        return "1 weiterer relevanter Artikel wurde nicht aufgenommen."
    return f"{anzahl} weitere relevante Artikel wurden nicht aufgenommen."
