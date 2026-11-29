"""Telegram length limits and explicit truncation of Unicode text."""

from datetime import datetime, timezone

from cio_info_agent.application.services.briefing_format import begrenze_utf16, formatiere_briefing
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
