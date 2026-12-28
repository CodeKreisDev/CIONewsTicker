"""Tests for DeepDiveService (FR8/FR9) using isolated in-memory fakes."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from cio_info_agent.application.ports.deep_dive_ports import (
    ArtikelQuelleError,
    QuelleNichtErlaubtError,
    QuelleNichtErreichbarError,
    QuelleNichtGefundenError,
    QuelleNichtLesbarError,
    QuellePaywallError,
    QuelleZeitueberschreitungError,
    QuelleZugriffVerweigertError,
)
from cio_info_agent.application.ports.llm_port import LLMAntwortUngueltigError, LLMNichtErreichbarError
from cio_info_agent.application.services.deep_dive import DeepDiveService
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.quelle import Quelle

_DATUM = date(2026, 11, 28)
_NOW = datetime(2026, 11, 28, 5, 0, tzinfo=timezone.utc)
_NUR_BRIEFING_ARTIKEL = "Deep Dives sind nur zu Artikeln aus dem heutigen Briefing möglich."


def _artikel(titel: str, link: str) -> Artikel:
    return Artikel.eingegangen(
        quelle=Quelle.HEISE, link=link, titel=titel, veroeffentlicht_am=_NOW, eingegangen_am=_NOW
    )


ERSTER = _artikel("BSI warnt vor Exchange-Lücke", "https://example.com/a")
ZWEITER = _artikel("ESG-Reporting wird Pflicht", "https://example.com/b")
DRITTER = _artikel("KI im Facility Management", "https://example.com/c")


class FakeRepository:
    def __init__(self, artikel_je_datum: dict[date, list[Artikel]]) -> None:
        self._artikel_je_datum = artikel_je_datum
        self.abgefragte_daten: list[date] = []
        self.warnungen: list[Artikel] = []

    def warnungen_fuer_datum(self, datum: date) -> list[Artikel]:
        return self.warnungen

    def artikel_fuer_datum(self, datum: date) -> list[Artikel]:
        self.abgefragte_daten.append(datum)
        return list(self._artikel_je_datum.get(datum, []))


class FakeSource:
    def __init__(self, text: str = "Volltext des Artikels.", fehler: Exception | None = None) -> None:
        self._text = text
        self._fehler = fehler
        self.geladene_links: list[str] = []

    def lade(self, link: str) -> str:
        self.geladene_links.append(link)
        if self._fehler is not None:
            raise self._fehler
        return self._text


class FakeLLM:
    def __init__(self, antwort: str = "Ausführliche Einordnung.", fehler: Exception | None = None) -> None:
        self._antwort = antwort
        self._fehler = fehler
        self.aufrufe: list[tuple[str, str]] = []

    def vertiefe(self, titel: str, text: str) -> str:
        self.aufrufe.append((titel, text))
        if self._fehler is not None:
            raise self._fehler
        return self._antwort


def _service(
    artikel: list[Artikel] | None = None,
    source: FakeSource | None = None,
    llm: FakeLLM | None = None,
) -> tuple[DeepDiveService, FakeRepository, FakeSource, FakeLLM]:
    repository = FakeRepository({_DATUM: [ERSTER, ZWEITER, DRITTER] if artikel is None else artikel})
    source = source or FakeSource()
    llm = llm or FakeLLM()
    return DeepDiveService(repository, source, llm), repository, source, llm


def test_nummer_waehlt_artikel_in_briefing_reihenfolge() -> None:
    service, repository, source, llm = _service()

    antwort = service.beantworte("2", _DATUM)

    assert repository.abgefragte_daten == [_DATUM]
    assert source.geladene_links == ["https://example.com/b"]
    assert llm.aufrufe == [("ESG-Reporting wird Pflicht", "Volltext des Artikels.")]
    assert "ESG-Reporting wird Pflicht" in antwort
    assert "Ausführliche Einordnung." in antwort


@pytest.mark.parametrize("referenz", ["#3", "Nr. 3", " 3 ", "3."])
def test_nummer_varianten_werden_erkannt(referenz: str) -> None:
    service, _, source, _ = _service()

    service.beantworte(referenz, _DATUM)

    assert source.geladene_links == ["https://example.com/c"]


@pytest.mark.parametrize("referenz", ["0", "4", "99"])
def test_nummer_ausserhalb_des_briefings_wird_abgelehnt(referenz: str) -> None:
    service, _, source, llm = _service()

    antwort = service.beantworte(referenz, _DATUM)

    assert "keinen Artikel Nr." in antwort
    assert "1 bis 3" in antwort
    assert source.geladene_links == [] and llm.aufrufe == []


def test_exakter_link_waehlt_artikel() -> None:
    service, _, source, _ = _service()

    service.beantworte("https://example.com/c", _DATUM)

    assert source.geladene_links == ["https://example.com/c"]


def test_titel_ohne_beachtung_der_gross_kleinschreibung() -> None:
    service, _, source, _ = _service()

    service.beantworte("  bsi WARNT vor   exchange-lücke ", _DATUM)

    assert source.geladene_links == ["https://example.com/a"]


def test_mehrdeutiger_titel_wird_abgelehnt() -> None:
    doppelt = _artikel("ESG-Reporting wird Pflicht", "https://example.org/b2")
    service, _, source, llm = _service([ERSTER, ZWEITER, doppelt])

    antwort = service.beantworte("esg-reporting wird pflicht", _DATUM)

    assert "nicht eindeutig" in antwort
    assert "2, 3" in antwort
    assert source.geladene_links == [] and llm.aufrufe == []


def test_sichtbarer_gekuerzter_titel_ist_eindeutig_referenzierbar() -> None:
    titel = "A" * 120 + " voller Titel"
    service, _, source, _ = _service([_artikel(titel, "https://example.com/long")])
    service.beantworte(titel[:119] + "…", _DATUM)
    assert source.geladene_links == ["https://example.com/long"]


@pytest.mark.parametrize("referenz", ["[NEU] [hoch] PHP: Lücke", "[NEU] PHP: Lücke"])
def test_titel_ist_mit_und_ohne_bsi_stufe_referenzierbar(referenz: str) -> None:
    artikel = _artikel("[NEU] [hoch] PHP: Lücke", "https://example.com/php")
    service, _, source, _ = _service([artikel])
    service.beantworte(referenz, _DATUM)
    assert source.geladene_links == [artikel.link]


def test_mehrdeutiger_gekuerzter_titel_verlangt_nummer() -> None:
    praefix = "A" * 120
    service, _, source, _ = _service([
        _artikel(praefix + " eins", "https://example.com/1"),
        _artikel(praefix + " zwei", "https://example.com/2"),
    ])
    assert "nicht eindeutig" in service.beantworte(praefix[:119] + "…", _DATUM)
    assert source.geladene_links == []


def test_unbekannte_referenz_wird_abgelehnt() -> None:
    service, _, source, _ = _service()

    antwort = service.beantworte("Quantencomputing", _DATUM)

    assert "keinen passenden Artikel" in antwort
    assert _NUR_BRIEFING_ARTIKEL in antwort
    assert source.geladene_links == []


def test_teiltitel_und_fremder_link_gelten_nicht_als_treffer() -> None:
    service, _, source, _ = _service()

    assert "keinen passenden Artikel" in service.beantworte("BSI warnt", _DATUM)
    antwort = service.beantworte("https://example.com/x", _DATUM)
    assert "keinen passenden Artikel" in antwort
    assert _NUR_BRIEFING_ARTIKEL in antwort
    assert source.geladene_links == []


def test_leere_referenz_fordert_angabe_an() -> None:
    service, repository, _, _ = _service()

    antwort = service.beantworte("   ", _DATUM)

    assert "Bitte gib an" in antwort
    assert repository.abgefragte_daten == []


def test_tag_ohne_versendete_artikel() -> None:
    service, _, source, _ = _service([])

    antwort = service.beantworte("1", _DATUM)

    assert antwort == f"Für den 28.11.2026 liegen keine versendeten Artikel vor. {_NUR_BRIEFING_ARTIKEL}"
    assert source.geladene_links == []


@pytest.mark.parametrize(
    ("fehler", "erwartet"),
    [
        (QuelleNichtGefundenError("404"), "nicht mehr verfügbar. "),
        (QuelleNichtErreichbarError("dns"), "Die Quelle ist derzeit nicht erreichbar."),
        (QuelleZeitueberschreitungError("timeout"), "nicht rechtzeitig geantwortet"),
        (QuellePaywallError("paywall"), "Bezahlschranke"),
        (QuelleZugriffVerweigertError("403"), "verweigert den Zugriff"),
        (QuelleZugriffVerweigertError("consent"), "Zustimmung im Browser"),
        (QuelleNichtErlaubtError("privat"), "keine erlaubte öffentliche Adresse"),
        (QuelleNichtLesbarError("pdf"), "nicht als lesbarer Text"),
        (ArtikelQuelleError("sonstiges"), "konnte nicht geladen werden"),
    ],
)
def test_quellenfehler_werden_nutzergerecht_gemeldet(fehler: Exception, erwartet: str) -> None:
    service, _, _, llm = _service(source=FakeSource(fehler=fehler))

    antwort = service.beantworte("1", _DATUM)

    assert erwartet in antwort
    assert "https://example.com/a" in antwort
    assert llm.aufrufe == []


def test_leerer_quelltext_wird_als_nicht_lesbar_gemeldet() -> None:
    service, _, _, llm = _service(source=FakeSource(text="  \n "))

    assert "nicht als lesbarer Text" in service.beantworte("1", _DATUM)
    assert llm.aufrufe == []


@pytest.mark.parametrize(
    ("fehler", "erwartet"),
    [
        (LLMNichtErreichbarError("down"), "nicht erreichbar"),
        (LLMAntwortUngueltigError("kaputt"), "keine verwertbare Antwort"),
    ],
)
def test_llm_fehler_werden_nutzergerecht_gemeldet(fehler: Exception, erwartet: str) -> None:
    service, _, _, _ = _service(llm=FakeLLM(fehler=fehler))

    assert erwartet in service.beantworte("1", _DATUM)


def test_leere_llm_antwort_wird_abgelehnt() -> None:
    service, _, _, _ = _service(llm=FakeLLM(antwort="   "))

    assert "keine verwertbare Antwort" in service.beantworte("1", _DATUM)


def test_unerwartete_fehler_werden_nicht_verschluckt() -> None:
    service, _, _, _ = _service(source=FakeSource(fehler=ValueError("Programmierfehler")))

    with pytest.raises(ValueError):
        service.beantworte("1", _DATUM)


def _antworttext(llm_antwort: str) -> str:
    service, *_ = _service(llm=FakeLLM(llm_antwort))
    return service.beantworte("1", _DATUM).split("\n\n", 1)[1]


def test_markdown_der_llm_antwort_wird_zu_klartext() -> None:
    antwort = _antworttext(
        "# Zusammenfassung\n\n## Fakten ##\nDienst **anacron** ist *kritisch* betroffen.\n\n---\n\n\n"
        "- **Betroffen:** `anacron 2.3`\n  * Kali Linux\n1. Patch einspielen\n"
        "> Zitat\n[Hinweis](https://example.com/x)\n```bash\napt upgrade\n```"
    )
    assert antwort == (
        "Zusammenfassung\n\nFakten\nDienst anacron ist kritisch betroffen.\n\n"
        "• Betroffen: anacron 2.3\n  • Kali Linux\n1. Patch einspielen\n"
        "Zitat\nHinweis (https://example.com/x)\napt upgrade"
    )


@pytest.mark.parametrize(
    "text",
    [
        "C# und F# sind betroffen",
        "#1 der Liste",
        "5 * 3 * 2 = 30",
        "snake_case_name und __init__.py",
        "Preis: 5 - 10 Euro",
        "2**10 und 2**12",
        "Dateien *.exe und *.dll",
        "• Punkt",
        "CVE-2026-1234 [Update] (hoch)",
        "Betroffen:\n> 90 % der Server",
        ">= 2.3 ist sicher",
    ],
)
def test_klartext_bleibt_unveraendert(text: str) -> None:
    assert _antworttext(text) == text


def test_antwort_nur_aus_markdown_zeichen_gilt_als_leer() -> None:
    service, *_ = _service(llm=FakeLLM("---\n```\n```\n***"))
    assert "keine verwertbare Antwort" in service.beantworte("1", _DATUM)


@pytest.mark.parametrize(
    ("markdown", "erwartet"),
    [
        ("Ausführen:\n```sudo apt upgrade```\nDanach neu starten.", "Ausführen:\nsudo apt upgrade\nDanach neu starten."),
        ("```\n* * * * * root /usr/bin/x.sh\n```", "* * * * * root /usr/bin/x.sh"),
        ("```bash\n# Dienst stoppen\nsystemctl stop anacron\n```", "# Dienst stoppen\nsystemctl stop anacron"),
        ("```yaml\nhosts:\n- web1\n```\n- Punkt", "hosts:\n- web1\n• Punkt"),
        ("Pfade `/var/**` und `/etc/**` sperren", "Pfade /var/** und /etc/** sperren"),
        ("Dienst **`anacron`** und *`cron`* prüfen", "Dienst anacron und cron prüfen"),
        ("Das ist *kritisch*.", "Das ist kritisch."),
        ("**Betroffen:**Version 2.3", "Betroffen:Version 2.3"),
        ("| A | B |\n|---|:--|\n| 1 | 2 |", "| A | B |\n| 1 | 2 |"),
        ('[Hinweis](https://example.com "Titel")', "Hinweis (https://example.com)"),
    ],
)
def test_klartext_erhaelt_code_und_inhalt(markdown: str, erwartet: str) -> None:
    assert _antworttext(markdown) == erwartet


@pytest.mark.parametrize("referenz", [
    "https://bsi.example/1", "[NEU] [kritisch] PHP: Lücke", "[neu] PHP: Lücke",
])
@pytest.mark.parametrize("artikel", [None, []])
def test_deep_dive_zu_bsi_warnung_verweist_auf_das_bsi(referenz: str, artikel: list[Artikel] | None) -> None:
    service, repository, source, llm = _service(artikel)
    repository.warnungen = [_artikel("[NEU] [kritisch] PHP: Lücke", "https://bsi.example/1")]
    antwort = service.beantworte(referenz, _DATUM)
    assert "BSI-Warnungen" in antwort
    assert antwort.endswith("\nhttps://bsi.example/1")
    assert source.geladene_links == [] and llm.aufrufe == []


def test_deep_dive_nennt_alle_bsi_warnungen_mit_demselben_titel() -> None:
    service, repository, _, _ = _service([])
    repository.warnungen = [
        _artikel("[NEU] [kritisch] PHP: Lücke", f"https://bsi.example/{i}") for i in (1, 2)
    ]
    assert service.beantworte("[NEU] PHP: Lücke", _DATUM).endswith(
        "\nhttps://bsi.example/1\nhttps://bsi.example/2"
    )
    assert service.beantworte("https://bsi.example/2", _DATUM).endswith("dort:\nhttps://bsi.example/2")


def test_deep_dive_an_einem_tag_nur_mit_bsi_warnungen() -> None:
    service, repository, _, _ = _service([])
    repository.warnungen = [_artikel("[NEU] [kritisch] PHP: Lücke", "https://bsi.example/1")]
    antwort = service.beantworte("1", _DATUM)
    assert "keine zusammengefassten Nachrichten" in antwort
    assert "keine versendeten Artikel" not in antwort


def test_deep_dive_zu_nachrichten_funktioniert_auch_neben_bsi_warnungen() -> None:
    service, repository, source, llm = _service([ERSTER])
    repository.warnungen = [_artikel("[NEU] [kritisch] PHP: Lücke", "https://bsi.example/1")]
    assert service.beantworte("1", _DATUM).startswith(f"Deep Dive: {ERSTER.titel}")
    assert source.geladene_links == [ERSTER.link] and len(llm.aufrufe) == 1
