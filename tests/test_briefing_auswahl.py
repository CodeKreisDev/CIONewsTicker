"""Tests for ranking and lifecycle rules for briefing candidates."""

from datetime import datetime, timedelta, timezone

import pytest

from cio_info_agent.application.services.briefing_auswahl import waehle_briefing_artikel
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.exception.ungueltiger_zustandsuebergang_error import (
    UngueltigerZustandsuebergangError,
)
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore

NOW = datetime(2026, 10, 24, 4, tzinfo=timezone.utc)


def artikel(nummer: int, score: int, minuten: int = 0) -> Artikel:
    return Artikel.eingegangen(
        quelle=Quelle.CIO_COM,
        link=f"https://example.com/{nummer}",
        titel=str(nummer),
        veroeffentlicht_am=NOW,
        eingegangen_am=NOW + timedelta(minutes=minuten),
    ).bewerte(RelevanzScore(score))


def test_auswahl_sorts_by_score_then_ingestion_time_and_transitions() -> None:
    kandidaten = [
        artikel(1, 7), artikel(2, 8), artikel(3, 10), artikel(4, 9),
        artikel(5, 8, 2), artikel(6, 8, 1), artikel(7, 6),
    ]
    auswahl = waehle_briefing_artikel(kandidaten)
    assert [a.titel for a in auswahl.ausgewaehlt] == ["3", "4", "5", "6", "2"]
    assert [a.titel for a in auswahl.nicht_ausgewaehlt] == ["1"]
    assert all(a.status == ArtikelStatus.IM_BRIEFING for a in auswahl.ausgewaehlt)
    assert auswahl.nicht_ausgewaehlt[0].status == ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT
    assert all(a.status == ArtikelStatus.BEWERTET for a in kandidaten)


def test_auswahl_handles_empty_and_fewer_than_three_candidates() -> None:
    assert waehle_briefing_artikel([]).ausgewaehlt == ()
    assert len(waehle_briefing_artikel([artikel(1, 7)]).ausgewaehlt) == 1


def test_equal_rank_is_deterministic_regardless_of_input_order() -> None:
    kandidaten = [artikel(i, 8) for i in range(6)]
    assert waehle_briefing_artikel(kandidaten) == waehle_briefing_artikel(reversed(kandidaten))


def test_duplicate_candidates_fail_instead_of_creating_duplicate_entries() -> None:
    kandidat = artikel(1, 8)
    with pytest.raises(ValueError, match="Duplicate"):
        waehle_briefing_artikel([kandidat, kandidat])


@pytest.mark.parametrize("methode", ["ins_briefing_aufnehmen", "nicht_auswaehlen"])
def test_transition_rejects_non_relevant_or_already_selected(methode: str) -> None:
    with pytest.raises(UngueltigerZustandsuebergangError):
        getattr(artikel(1, 6), methode)()
    with pytest.raises(UngueltigerZustandsuebergangError):
        getattr(artikel(2, 8).ins_briefing_aufnehmen(), methode)()
