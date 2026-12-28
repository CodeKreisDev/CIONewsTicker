"""Deterministic ranking of the briefing candidates."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable

from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus


def _rang(artikel: Artikel) -> tuple[int, datetime, datetime]:
    score = artikel.relevanz_score
    if score is None:
        raise ValueError("A briefing candidate must have a relevance score.")
    return score.wert, artikel.eingegangen_am, artikel.veroeffentlicht_am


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
