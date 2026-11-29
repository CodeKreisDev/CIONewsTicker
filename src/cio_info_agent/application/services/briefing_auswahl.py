"""Deterministic selection of the highest-ranked briefing candidates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus

_MAX_ARTIKEL = 5


@dataclass(frozen=True)
class BriefingAuswahl:
    ausgewaehlt: tuple[Artikel, ...]
    nicht_ausgewaehlt: tuple[Artikel, ...]


def _rang(artikel: Artikel) -> tuple[int, datetime]:
    score = artikel.relevanz_score
    if score is None:
        raise ValueError("A briefing candidate must have a relevance score.")
    return score.wert, artikel.eingegangen_am


def waehle_briefing_artikel(artikel: Iterable[Artikel]) -> BriefingAuswahl:
    """Rank relevant candidates by score, ingestion time and stable identity.

    The returned transitions are not persisted: the caller must commit them
    together with the briefing, so a failed synthesis does not lose candidates.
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

    # ID is the final tie-breaker when score and ingestion timestamp match.
    kandidaten.sort(key=lambda a: a.id.wert)
    kandidaten.sort(key=_rang, reverse=True)
    return BriefingAuswahl(
        ausgewaehlt=tuple(a.ins_briefing_aufnehmen() for a in kandidaten[:_MAX_ARTIKEL]),
        nicht_ausgewaehlt=tuple(a.nicht_auswaehlen() for a in kandidaten[_MAX_ARTIKEL:]),
    )
