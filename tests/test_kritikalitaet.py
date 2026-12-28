"""Severity labels in the titles of BSI advisories."""

from datetime import datetime, timezone

import pytest

from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.kritikalitaet import Kritikalitaet, ohne_kritikalitaet
from cio_info_agent.domain.artikel.quelle import Quelle

NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)


@pytest.mark.parametrize(("titel", "stufe"), [
    ("[NEU] [kritisch] A", Kritikalitaet.KRITISCH),
    ("[NEU] [HOCH] A", Kritikalitaet.HOCH),
    ("[UPDATE] [mittel] A", Kritikalitaet.MITTEL),
    ("[niedrig] A", Kritikalitaet.NIEDRIG),
    ("[niedrig] [hoch] A", Kritikalitaet.HOCH),
    ("[NEU] hoch A", None),
])
def test_severity_is_read_from_the_label_in_the_title(titel, stufe) -> None:
    assert Kritikalitaet.aus_titel(titel) is stufe


def test_only_bsi_articles_have_a_severity() -> None:
    def artikel(quelle: Quelle) -> Artikel:
        return Artikel.eingegangen(quelle, "https://example.com/a", "[hoch] A", NOW, NOW)

    assert artikel(Quelle.BSI).kritikalitaet is Kritikalitaet.HOCH
    assert artikel(Quelle.HEISE).kritikalitaet is None


def test_title_without_label_is_never_empty() -> None:
    assert ohne_kritikalitaet("[NEU] [hoch] PHP: Lücke") == "[NEU] PHP: Lücke"
    assert ohne_kritikalitaet("[hoch]") == "[hoch]"
