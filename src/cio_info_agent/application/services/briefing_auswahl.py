"""Deterministic ranking of the briefing candidates."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Mapping

from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.betroffenheit.betroffenheit import Betroffenheit


def _rang(artikel: Artikel) -> tuple[bool, int, datetime, datetime]:
    score = artikel.relevanz_score
    if score is None:
        raise ValueError("A briefing candidate must have a relevance score.")
    # The BSI publishes up to hundreds of advisories a day; they only fill the
    # slots that other news leave free. Priority warnings have their own blocks.
    return artikel.quelle != Quelle.BSI, score.wert, artikel.eingegangen_am, artikel.veroeffentlicht_am


def ist_vorrangige_warnung(
    artikel: Artikel, abgeglichen: Mapping[ArtikelId, Betroffenheit],
) -> bool:
    """Return True for a warning that is reported in any case and without a summary.

    These are all critical ones, and high ones that concern a component in use.
    """
    if artikel.ist_kritische_warnung():
        return True
    ergebnis = abgeglichen.get(artikel.id)
    return artikel.ist_hohe_warnung() and ergebnis is not None and ergebnis.nutzt_komponente()


def rangiere_kandidaten(artikel: Iterable[Artikel]) -> list[Artikel]:
    """Return the relevant candidates, best first.

    Articles of one feed run share their ingestion time, so the publication
    date decides between them.
    """
    kandidaten = [
        a for a in artikel
        if a.status == ArtikelStatus.BEWERTET
        and a.relevanz_score is not None
        and a.relevanz_score.ist_relevant()
    ]
    ids = {a.id for a in kandidaten}
    if len(ids) != len(kandidaten):
        raise ValueError("Duplicate Artikel IDs in briefing candidates.")

    # ID is the final tie-breaker when score and both timestamps match.
    kandidaten.sort(key=lambda a: a.id.wert)
    kandidaten.sort(key=_rang, reverse=True)
    return kandidaten
