"""Telegram length limits and explicit truncation of Unicode text."""

from datetime import datetime, timezone

from cio_info_agent.application.services.briefing_format import (
    begrenze_utf16, formatiere_briefing, sichtbare_laenge,
)
from cio_info_agent.application.services.briefing_service import BriefingEintrag
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.quelle import Quelle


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
    result = formatiere_briefing("", entries)
    assert len(result.encode("utf-16-le")) // 2 <= 4096
    assert result.count("…") == 10


def test_reserved_markdown_characters_are_escaped_exactly() -> None:
    now = datetime.now(timezone.utc)
    artikel = Artikel.eingegangen(
        Quelle.CIO_COM, "https://example.com/a_(b)?c=1&d=*2", r"_*[]()~`>#+-=|{}.!\ Titel", now, now,
    )
    eintrag = BriefingEintrag(artikel, "Enterprise IT & Cyber", r"50 % _*[]()~`>#+-=|{}.!\ Ende")
    escaped = r"\_\*\[\]\(\)\~\`\>\#\+\-\=\|\{\}\.\!\\"
    assert formatiere_briefing("Hinweis (1)!", [eintrag]) == (
        "*Dein CIO\\-Briefing*\n"
        "Hinweis \\(1\\)\\!\n"
        "\n*Enterprise IT & Cyber*\n"
        rf"1\. [{escaped} Titel](https://example.com/a_(b\)?c=1&d=*2)" "\n"
        f"50 % {escaped} Ende"
    )


def test_critical_warnings_form_their_own_block_before_the_news() -> None:
    now = datetime.now(timezone.utc)
    warnung = Artikel.eingegangen(
        Quelle.BSI, "https://bsi.example/w?name=1", "[NEU] [kritisch] PHP: Lücke", now, now,
    )
    news = Artikel.eingegangen(Quelle.CIO_COM, "https://example.com/a", "News", now, now)
    eintrag = BriefingEintrag(news, "Enterprise IT & Cyber", "Kurz")
    block = "\n*Kritische BSI\\-Warnungen*\n• [\\[NEU\\] PHP: Lücke](https://bsi.example/w?name=1)\n"
    assert formatiere_briefing("Hinweis", [eintrag], [warnung]) == (
        f"*Dein CIO\\-Briefing*\n{block}\nHinweis\n\n*Enterprise IT & Cyber*\n"
        "1\\. [News](https://example.com/a)\nKurz"
    )
    assert formatiere_briefing("Keine News", [], [warnung]) == (
        f"*Dein CIO\\-Briefing*\n{block}\nKeine News"
    )


def test_visible_length_counts_neither_link_targets_nor_markup() -> None:
    now = datetime.now(timezone.utc)
    titel = r"😀 [a](b) *c* \ d"
    artikel = Artikel.eingegangen(Quelle.CIO_COM, "https://example.com/a_(b)?c=*1", titel, now, now)
    eintrag = BriefingEintrag(artikel, "Enterprise IT & Cyber", "Ende (1)!")
    sichtbar = f"Dein CIO-Briefing\n\nEnterprise IT & Cyber\n1. {titel}\nEnde (1)!"
    assert sichtbare_laenge(formatiere_briefing("", [eintrag])) == len(sichtbar) + 1
