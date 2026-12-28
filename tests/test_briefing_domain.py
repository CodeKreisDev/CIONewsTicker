"""Tests for the independent briefing aggregate invariants."""

from datetime import date

import pytest

from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.briefing.briefing import Briefing, BriefingPosition, Kategorie


def position(number: int) -> BriefingPosition:
    return BriefingPosition(ArtikelId(str(number)), Kategorie.ENTERPRISE_IT_CYBER, "Kurzfassung")


def test_briefing_accepts_unique_article_ids_and_an_explicit_empty_case() -> None:
    assert len(Briefing(date.today(), tuple(position(i) for i in range(5)), "").positionen) == 5
    assert Briefing(date.today(), (), "Kein relevantes Briefing heute.").positionen == ()


def test_briefing_rejects_too_many_duplicates_and_silent_empty_case() -> None:
    with pytest.raises(ValueError):
        Briefing(date.today(), tuple(position(i) for i in range(6)), "")
    with pytest.raises(ValueError):
        Briefing(date.today(), (position(1), position(1)), "")
    with pytest.raises(ValueError):
        Briefing(date.today(), (), "")


def test_briefing_position_rejects_invalid_category_and_summary() -> None:
    with pytest.raises(ValueError):
        BriefingPosition(ArtikelId("1"), "unknown", "Text")
    with pytest.raises(ValueError):
        BriefingPosition(ArtikelId("1"), Kategorie.REAL_ESTATE_ESG, " ")


def test_briefing_summary_is_limited_to_300_characters() -> None:
    assert BriefingPosition(ArtikelId("1"), Kategorie.REAL_ESTATE_ESG, "x" * 300)
    with pytest.raises(ValueError, match="300"):
        BriefingPosition(ArtikelId("1"), Kategorie.REAL_ESTATE_ESG, "x" * 301)


def test_briefing_rejects_a_warning_that_is_listed_twice() -> None:
    warnung = ArtikelId("warnung")
    position = BriefingPosition(warnung, Kategorie.ENTERPRISE_IT_CYBER, "Text")
    assert Briefing(date(2026, 10, 26), (), "Leer", (warnung,)).warnungen == (warnung,)
    with pytest.raises(ValueError, match="duplicate"):
        Briefing(date(2026, 10, 26), (), "Leer", (warnung, warnung))
    with pytest.raises(ValueError, match="duplicate"):
        Briefing(date(2026, 10, 26), (position,), "", (warnung,))
