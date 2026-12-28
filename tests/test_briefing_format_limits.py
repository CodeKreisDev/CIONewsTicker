"""Telegram length limits and explicit truncation of Unicode text."""

from datetime import date, datetime, timezone

import pytest

from cio_info_agent.application.services.briefing_format import (
    begrenze_utf16, formatiere_briefing, sichtbare_laenge,
)
from cio_info_agent.application.services.briefing_service import BriefingEintrag
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore

DATE = date(2026, 12, 29)
KOPF = "📰 *Dein CIO\\-Briefing*\nDienstag, 29\\.12\\.2026"


def test_utf16_truncation_respects_non_bmp_characters() -> None:
    text = begrenze_utf16("😀" * 150, 120)
    assert len(text.encode("utf-16-le")) // 2 <= 120
    assert text.endswith("…")
    assert begrenze_utf16("kurz", 10) == "kurz"


def test_five_long_unicode_entries_fit_in_telegram_message() -> None:
    now = datetime.now(timezone.utc)
    entries = []
    for i in range(5):
        artikel = Artikel.eingegangen(
            Quelle.BSI, f"https://example.com/{i}", "😀" * 300, now, now,
        )
        entries.append(BriefingEintrag(artikel, "Enterprise IT & Cyber", "😀" * 400))
    result = formatiere_briefing(DATE, "", entries)
    assert len(result.encode("utf-16-le")) // 2 <= 4096
    assert result.count("…") == 10


def test_reserved_markdown_characters_are_escaped_exactly() -> None:
    now = datetime.now(timezone.utc)
    artikel = Artikel.eingegangen(
        Quelle.CIO_COM, "https://example.com/a_(b)?c=1&d=*2", r"_*[]()~`>#+-=|{}.!\ Titel", now, now,
    )
    eintrag = BriefingEintrag(artikel, "Enterprise IT & Cyber", r"50 % _*[]()~`>#+-=|{}.!\ Ende")
    escaped = r"\_\*\[\]\(\)\~\`\>\#\+\-\=\|\{\}\.\!\\"
    assert formatiere_briefing(DATE, "Hinweis (1)!", [eintrag]) == (
        f"{KOPF}\n\n💻 *Enterprise IT & Cyber*\n\n"
        rf"*1\. [{escaped} Titel](https://example.com/a_(b\)?c=1&d=*2)*" "\n"
        f">50 % {escaped} Ende\n\n"
        "ℹ️ Hinweis \\(1\\)\\!"
    )


def test_critical_warnings_form_their_own_block_before_the_news() -> None:
    now = datetime.now(timezone.utc)
    warnung = Artikel.eingegangen(
        Quelle.BSI, "https://bsi.example/w?name=1", "[NEU] [kritisch] PHP: Lücke", now, now,
    )
    news = Artikel.eingegangen(Quelle.CIO_COM, "https://example.com/a", "News", now, now)
    eintrag = BriefingEintrag(news, "Enterprise IT & Cyber", "Kurz")
    block = (
        "🚨 *Kritische BSI\\-Warnungen*\n⭐ Relevanz 10/10 · 🔴 Kritikalität kritisch\n"
        "• [\\[NEU\\] PHP: Lücke](https://bsi.example/w?name=1)"
    )
    assert formatiere_briefing(DATE, "Hinweis", [eintrag], [warnung]) == (
        f"{KOPF}\n\n{block}\n\n💻 *Enterprise IT & Cyber*\n\n"
        "*1\\. [News](https://example.com/a)*\n>Kurz\n\nℹ️ Hinweis"
    )
    assert formatiere_briefing(DATE, "Keine News", [], [warnung]) == (
        f"{KOPF}\n\n{block}\n\nℹ️ Keine News"
    )


@pytest.mark.parametrize(("quelle", "titel", "erwartet"), [
    (Quelle.BSI, "[NEU] [hoch] PHP: Lücke",
     "*1\\. [\\[NEU\\] PHP: Lücke](https://example.com/a)*\n⭐ Relevanz 8/10 · 🟠 Kritikalität hoch"),
    (Quelle.BSI, "[NEU] PHP: Lücke",
     "*1\\. [\\[NEU\\] PHP: Lücke](https://example.com/a)*\n⭐ Relevanz 8/10\n"),
    (Quelle.HEISE, "PHP: Lücke", "*1\\. [PHP: Lücke](https://example.com/a)*\n⭐ Relevanz 8/10\n"),
])
def test_news_show_their_score_and_the_severity_if_the_bsi_rates_one(quelle, titel, erwartet) -> None:
    now = datetime.now(timezone.utc)
    artikel = Artikel.eingegangen(
        quelle, "https://example.com/a", titel, now, now,
    ).bewerte(RelevanzScore(8))
    eintrag = BriefingEintrag(artikel, "Real Estate & ESG", "Kurz")
    assert erwartet in formatiere_briefing(DATE, "", [eintrag])


def test_every_line_of_a_summary_is_quoted() -> None:
    now = datetime.now(timezone.utc)
    artikel = Artikel.eingegangen(Quelle.HEISE, "https://example.com/a", "News", now, now)
    eintrag = BriefingEintrag(artikel, "Real Estate & ESG", "Eins\nzwei > drei")
    assert formatiere_briefing(DATE, "", [eintrag]).endswith("\n>Eins\n>zwei \\> drei")


def test_visible_length_counts_neither_link_targets_nor_markup() -> None:
    now = datetime.now(timezone.utc)
    titel = r"😀 [a](b) *c* > \ d"
    artikel = Artikel.eingegangen(Quelle.CIO_COM, "https://example.com/a_(b)?c=*1", titel, now, now)
    eintrag = BriefingEintrag(artikel, "Enterprise IT & Cyber", "Ende (1)!")
    sichtbar = (
        "📰 Dein CIO-Briefing\nDienstag, 29.12.2026\n\n💻 Enterprise IT & Cyber\n\n"
        f"1. {titel}\nEnde (1)!"
    )
    assert sichtbare_laenge(formatiere_briefing(DATE, "", [eintrag])) == (
        len(sichtbar.encode("utf-16-le")) // 2
    )
