"""Create a briefing from scored articles without coupling it to a transport."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Mapping, Protocol, Sequence

from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
    LLMPort,
)
from cio_info_agent.application.services.briefing_auswahl import (
    ist_vorrangige_warnung,
    rangiere_kandidaten,
)
from cio_info_agent.application.services.briefing_format import (
    formatiere_briefing,
    sichtbare_laenge,
    sichtbarer_titel,
)
from cio_info_agent.application.services.scoring_service import MAX_AUSFAELLE_IN_FOLGE
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.artikel.link import ist_gueltiger_artikel_link
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.betroffenheit.betroffenheit import Betroffenheit
from cio_info_agent.domain.briefing.briefing import MAX_ARTIKEL, BriefingPosition, Kategorie

LOG = logging.getLogger(__name__)

_QUELLEN_GEPRUEFT = "Die verfügbaren Nachrichtenquellen wurden geprüft."
_ALLE_QUELLEN_AUSGEFALLEN = "Hinweis: Alle Nachrichtenquellen waren nicht erreichbar."
_MAX_ZEICHEN_UEBERSPRUNGENE = 500
# Limits of one Telegram message: 4096 characters, less a reserve because a
# rejected message would block the whole day, and 100 links or other entities,
# of which the news, headings and hints need up to 60.
_MAX_ZEICHEN_NACHRICHT = 4000
_MAX_WARNUNGEN = 40


@dataclass(frozen=True)
class BriefingEintrag:
    artikel: Artikel
    kategorie: str
    zusammenfassung: str


class BriefingRepositoryPort(Protocol):
    def existiert_fuer_datum(self, datum: date) -> bool: ...

    def kandidaten(self) -> list[Artikel]: ...

    def abgeglichene_kandidaten(self) -> dict[ArtikelId, Betroffenheit]:
        """Return the stored scan results of the candidates that have one."""
        ...

    def erstelle(
        self, datum: date, eintraege: list[BriefingEintrag],
        nicht_ausgewaehlt: tuple[Artikel, ...], leertext: str,
        warnungen: tuple[Artikel, ...] = (),
        betroffenheit: Mapping[ArtikelId, Betroffenheit] | None = None,
    ) -> bool:
        """Store the briefing; return False if one already exists for the date."""
        ...


class BetroffenheitPort(Protocol):
    def pruefe(self, artikel: Sequence[Artikel]) -> dict[ArtikelId, Betroffenheit]:
        """Return one result per article, also if the scan fails."""
        ...


class BriefingService:
    def __init__(
        self, repository: BriefingRepositoryPort, llm: LLMPort,
        betroffenheit: BetroffenheitPort | None = None,
    ) -> None:
        self._repository = repository
        self._llm = llm
        self._betroffenheit = betroffenheit

    def erstelle(
        self, datum: date, alle_quellen_ausgefallen: bool = False, hinweis: str = "",
        letzter_versuch: bool = True, nachrichten_unvollstaendig: bool = False,
    ) -> bool:
        """Create at most one briefing per date; return False if none was stored.

        An article without a usable summary is replaced by the next-ranked one.
        If the briefing names it with its link, it counts as reported and is no
        longer a candidate. If the LLM was unreachable and slots stay free or went
        to BSI advisories instead of news, only the last attempt stores the briefing.

        Critical BSI warnings and high ones that concern the scanned repository are
        listed in addition to the articles and need no summary. Those that do not fit
        into the message stay candidates and come first in the next one.
        `nachrichten_unvollstaendig` says that news could not be scored, so the text
        must not state that there are no other relevant ones.

        Raises:
            RuntimeError: if the LLM was unreachable, nothing could be summarised
                in the last attempt and there is no such warning either.
        """
        if self._repository.existiert_fuer_datum(datum):
            return False
        alle = rangiere_kandidaten(self._repository.kandidaten())
        abgeglichen = self._repository.abgeglichene_kandidaten()
        # Critical ones first, then the oldest, so that newer warnings never overtake
        # held-back ones of the same severity.
        vorrangige = sorted(
            (a for a in alle if ist_vorrangige_warnung(a, abgeglichen)),
            key=lambda a: (
                not a.ist_kritische_warnung(), a.eingegangen_am, a.veroeffentlicht_am, a.id.wert,
            ),
        )
        kandidaten = [a for a in alle if not ist_vorrangige_warnung(a, abgeglichen)]
        eintraege, uebersprungen, llm_ausgefallen = self._fasse_beste_zusammen(kandidaten)
        # BSI advisories that took the slots of unsummarised news are no substitute.
        verdraengt = any(e.artikel.quelle == Quelle.BSI for e in eintraege) and any(
            a.quelle != Quelle.BSI for a in uebersprungen
        )
        unvollstaendig = len(eintraege) < MAX_ARTIKEL or verdraengt
        if llm_ausgefallen and unvollstaendig and not letzter_versuch:
            LOG.error("LLM was unavailable during synthesis; the preparation will be repeated")
            return False
        if llm_ausgefallen and not eintraege and not vorrangige:
            raise RuntimeError("No briefing candidate could be summarised.")

        betroffenheit = dict(abgeglichen)
        if self._betroffenheit:
            betroffenheit |= self._betroffenheit.pruefe([
                a for a in [*vorrangige[:_MAX_WARNUNGEN], *(e.artikel for e in eintraege)]
                if a.id not in abgeglichen
            ])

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
            if vorrangige and nachrichten_unvollstaendig:
                einleitung = ["Die Nachrichten konnten heute nicht vollständig ausgewertet werden."]
            elif vorrangige:
                einleitung = ["Keine weiteren relevanten Nachrichten heute.", quellen_geprueft]
            else:
                einleitung = ["Kein relevantes Briefing heute.", quellen_geprueft]
            hinweise = [*einleitung, *hinweise]
        trenner = "\n" if kandidaten else " "
        text, warnungen = _mit_passenden_warnungen(
            datum, trenner.join(h for h in hinweise if h), trenner, eintraege, vorrangige,
            betroffenheit,
        )
        erledigt = tuple(a.nicht_auswaehlen() for a in [*nicht_ausgewaehlt, *genannt])
        return self._repository.erstelle(
            datum, eintraege, erledigt, text, tuple(a.ins_briefing_aufnehmen() for a in warnungen),
            betroffenheit,
        )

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


def _mit_passenden_warnungen(
    datum: date, text: str, trenner: str, eintraege: list[BriefingEintrag],
    vorrangige: list[Artikel], betroffenheit: Mapping[ArtikelId, Betroffenheit],
) -> tuple[str, list[Artikel]]:
    """Return the text and as many warnings as fit into the message, newest first."""
    for anzahl in range(min(len(vorrangige), _MAX_WARNUNGEN), -1, -1):
        warnungen = vorrangige[:anzahl][::-1]
        spaetere = _hinweis_spaetere_warnungen(len(vorrangige) - anzahl)
        ganzer_text = trenner.join(t for t in (text, spaetere) if t)
        nachricht = formatiere_briefing(
            datum, ganzer_text, eintraege, warnungen, betroffenheit,
        )
        if sichtbare_laenge(nachricht) <= _MAX_ZEICHEN_NACHRICHT:
            return ganzer_text, warnungen
    return text, []


def _hinweis_spaetere_warnungen(anzahl: int) -> str:
    if anzahl == 0:
        return ""
    if anzahl == 1:
        return "1 weitere wichtige BSI-Warnung folgt im nächsten Briefing."
    return f"{anzahl} weitere wichtige BSI-Warnungen folgen in den nächsten Briefings."


def _hinweis_weitere(anzahl: int) -> str:
    if anzahl == 0:
        return ""
    if anzahl == 1:
        return "1 weiterer relevanter Artikel wurde nicht aufgenommen."
    return f"{anzahl} weitere relevante Artikel wurden nicht aufgenommen."
