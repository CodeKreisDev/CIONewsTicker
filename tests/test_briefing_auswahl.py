"""Tests for ranking and lifecycle rules for briefing candidates."""

from datetime import datetime, timedelta, timezone

import pytest

from cio_info_agent.application.services.briefing_auswahl import rangiere_kandidaten
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.exception.ungueltiger_zustandsuebergang_error import (
    UngueltigerZustandsuebergangError,
)
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore

NOW = datetime(2026, 10, 24, 4, tzinfo=timezone.utc)


def artikel(nummer: int, score: int, minuten: int = 0, alter_stunden: int = 0,
            quelle: Quelle = Quelle.CIO_COM) -> Artikel:
    return Artikel.eingegangen(
        quelle=quelle,
        link=f"https://example.com/{nummer}",
        titel=str(nummer),
        veroeffentlicht_am=NOW - timedelta(hours=alter_stunden),
        eingegangen_am=NOW + timedelta(minutes=minuten),
    ).bewerte(RelevanzScore(score))


def test_ranking_uses_score_then_ingestion_time_and_drops_irrelevant_articles() -> None:
    kandidaten = [
        artikel(1, 7), artikel(2, 8), artikel(3, 10), artikel(4, 9),
        artikel(5, 8, 2), artikel(6, 8, 1), artikel(7, 6),
    ]
    assert [a.titel for a in rangiere_kandidaten(kandidaten)] == ["3", "4", "5", "6", "2", "1"]


def test_publication_date_decides_within_the_same_ingestion_run() -> None:
    kandidaten = [artikel(i, 8, alter_stunden=i) for i in (3, 1, 2)]
    assert [a.titel for a in rangiere_kandidaten(kandidaten)] == ["1", "2", "3"]


def test_no_candidates_give_an_empty_ranking() -> None:
    assert rangiere_kandidaten([]) == []


def test_equal_rank_is_deterministic_regardless_of_input_order() -> None:
    kandidaten = [artikel(i, 8) for i in range(6)]
    assert rangiere_kandidaten(kandidaten) == rangiere_kandidaten(reversed(kandidaten))


def test_duplicate_candidates_fail_instead_of_creating_duplicate_entries() -> None:
    kandidat = artikel(1, 8)
    with pytest.raises(ValueError, match="Duplicate"):
        rangiere_kandidaten([kandidat, kandidat])


@pytest.mark.parametrize("methode", ["ins_briefing_aufnehmen", "nicht_auswaehlen"])
def test_transition_rejects_non_relevant_or_already_selected(methode: str) -> None:
    with pytest.raises(UngueltigerZustandsuebergangError):
        getattr(artikel(1, 6), methode)()
    with pytest.raises(UngueltigerZustandsuebergangError):
        getattr(artikel(2, 8).ins_briefing_aufnehmen(), methode)()


def test_bsi_advisories_rank_behind_all_other_news() -> None:
    kandidaten = [
        artikel(1, 8, minuten=5, quelle=Quelle.BSI), artikel(2, 9, quelle=Quelle.BSI),
        artikel(3, 7), artikel(4, 8, quelle=Quelle.HEISE),
    ]
    assert [a.titel for a in rangiere_kandidaten(kandidaten)] == ["4", "3", "2", "1"]
