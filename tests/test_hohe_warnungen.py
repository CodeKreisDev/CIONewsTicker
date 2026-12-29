"""High-severity BSI advisories that concern the scanned repository are always reported."""

import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

import cio_info_agent.infrastructure.runtime as module
from cio_info_agent.application.ports.betroffenheit_ports import (
    Bestand, BestandNichtLesbarError, Bestandteil, Produkt,
)
from cio_info_agent.application.ports.feed_port import FeedEintrag
from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError, LLMNichtErreichbarError,
)
from cio_info_agent.application.services.betroffenheit_service import BetroffenheitService
from cio_info_agent.application.services.briefing_format import formatiere_briefing, sichtbare_laenge
from cio_info_agent.application.services.briefing_service import BriefingService
from cio_info_agent.application.services.hohe_warnungen_service import Abgleich, HoheWarnungenService
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.exception.ungueltiger_zustandsuebergang_error import (
    UngueltigerZustandsuebergangError,
)
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore
from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime

MONTAG = date(2026, 11, 30)
NOW = datetime(2026, 11, 30, 3, tzinfo=timezone.utc)
UEBERSCHRIFT = "🚨 *Hohe BSI\\-Warnungen zum eigenen System*"


def um(stunde: int, minute: int = 0, tag: int = 0) -> datetime:
    return datetime(2026, 11, 30, stunde, minute, tzinfo=BERLIN) + timedelta(days=tag)


class Repository:
    name = "Repo"

    def __init__(self) -> None:
        self.fehler: Exception | None = None

    def __enter__(self):
        if self.fehler:
            raise self.fehler
        return self

    def __exit__(self, *args) -> None: ...

    def bestand(self) -> Bestand:
        return Bestand(npm=(Bestandteil("beispiel", "5.0.3", True),))

    def zaehle_erwaehnungen(self, begriff: str) -> int:
        return int(begriff == "Erwähntes")


class Details:
    def lies(self, artikel) -> str:
        return ""


class LLM:
    """Titles with "Beispiel" name a component of the repository."""

    def __init__(self) -> None:
        self.scores: dict[str, int] = {}
        self.ausgefallen = False
        self.produkte_fehler: dict[str, Exception] = {}
        self.zusammenfassung_fehler: Exception | None = None
        self.abgeglichen: list[str] = []
        self.bewertet: list[str] = []

    def nenne_betroffene_produkte(self, titel, beschreibung, details):
        self.abgeglichen.append(titel)
        if self.ausgefallen:
            raise LLMNichtErreichbarError("down")
        if titel in self.produkte_fehler:
            raise self.produkte_fehler[titel]
        if "Beispiel" in titel:
            bereiche = () if "unklar" in titel else ("<5.0.5",)
            return [Produkt("Beispiel", npm=("beispiel",), bereiche=bereiche)]
        return [Produkt("Erwähntes" if "Erwähntes" in titel else "Fremdes")]

    def bewerte_relevanz(self, titel, beschreibung):
        self.bewertet.append(titel)
        if self.ausgefallen:
            raise LLMNichtErreichbarError("down")
        return self.scores.get(titel, 8)

    def fasse_zusammen(self, titel, beschreibung):
        if self.ausgefallen:
            raise LLMNichtErreichbarError("down")
        if self.zusammenfassung_fehler:
            raise self.zusammenfassung_fehler
        return "Enterprise IT & Cyber", f"Kurzfassung {titel}"


class Feeds:
    def __init__(self) -> None:
        self.bsi: list[str] = []
        self.news: list[str] = []

    def lies_eintraege(self, feed_url: str) -> list[FeedEintrag]:
        titel = {
            module.QUELLEN_FEED_URLS[Quelle.BSI]: self.bsi,
            module.QUELLEN_FEED_URLS[Quelle.CIO_COM]: self.news,
        }.get(feed_url, [])
        return [FeedEintrag(f"https://example.com/{hash(t)}", t, None) for t in titel]


class Umgebung:
    def __init__(self, db_path) -> None:
        self.db_path = db_path
        self.feeds, self.llm, self.repository = Feeds(), LLM(), Repository()
        self.gesendet: list[str] = []
        self.runtime = Runtime(AppConfig("token", "123", "key"), db_path, "fake")
        self.runtime.erstelle_llm = lambda: self.llm
        self.runtime._erstelle_scan = lambda llm: BetroffenheitService(self.repository, llm, Details())
        self.runtime._sende = self._sende

    async def _sende(self, nachricht: str) -> None:
        self.gesendet.append(nachricht)

    def tag(self, tag: int = 0) -> str:
        self.runtime.vorbereiten(um(4, tag=tag))
        self.runtime.vorbereiten(um(6, 45, tag=tag))
        self.runtime.zustellen(um(7, tag=tag))
        return self.gesendet[-1]


@pytest.fixture
def umgebung(tmp_path, monkeypatch) -> Umgebung:
    result = Umgebung(tmp_path / "test.db")
    monkeypatch.setattr(module, "FeedparserAdapter", lambda: result.feeds)
    return result


# --- The whole pipeline ---


def test_concerned_advisory_is_reported_in_addition_to_the_news(umgebung) -> None:
    umgebung.feeds.news = list("ABCDE")
    umgebung.feeds.bsi = ["[NEU] [hoch] Beispiel: Lücke", "[NEU] [hoch] Fremdes: Lücke"]
    nachricht = umgebung.tag()
    assert (
        f"{UEBERSCHRIFT}\n⭐ Relevanz 10/10 · 🟠 Kritikalität hoch\n• [\\[NEU\\] Beispiel: Lücke]"
    ) in nachricht
    assert "🛑 Repo betroffen: beispiel 5\\.0\\.3" in nachricht
    assert nachricht.count("Kurzfassung") == 5
    assert "Fremdes" not in nachricht


def test_advisory_that_the_llm_finds_irrelevant_is_still_reported(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke", "[hoch] Fremdes: Lücke"]
    umgebung.llm.scores = {t: 2 for t in umgebung.feeds.bsi}
    nachricht = umgebung.tag()
    assert "Beispiel: Lücke" in nachricht and "Fremdes" not in nachricht
    assert "Keine weiteren relevanten Nachrichten heute" in nachricht
    assert umgebung.llm.bewertet == ["[hoch] Fremdes: Lücke"]


def test_use_in_an_unclear_version_is_reported_as_well(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke in unklarer Version"]
    umgebung.llm.scores = {umgebung.feeds.bsi[0]: 2}
    nachricht = umgebung.tag()
    assert UEBERSCHRIFT in nachricht
    assert "⚠️ Repo prüfen: nutzt beispiel 5\\.0\\.3" in nachricht


def test_critical_block_stands_above_the_high_one(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke", "[kritisch] Fremdes: Lücke"]
    nachricht = umgebung.tag()
    assert 0 < nachricht.index("Kritische BSI") < nachricht.index("Hohe BSI") < nachricht.index("ℹ️")


def test_mere_mention_in_the_code_gives_no_priority(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Erwähntes: Lücke"]
    nachricht = umgebung.tag()
    assert UEBERSCHRIFT not in nachricht
    assert "🔎 Repo: im Code erwähnt" in nachricht


def test_advisories_are_compared_and_reported_only_once(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke", "[hoch] Fremdes: Lücke"]
    nachrichten = [umgebung.tag(tag) for tag in range(3)]
    assert ["Beispiel: Lücke" in n for n in nachrichten] == [True, False, False]
    assert sorted(umgebung.llm.abgeglichen) == ["[hoch] Beispiel: Lücke", "[hoch] Fremdes: Lücke"]


def test_other_severities_are_not_compared_in_advance(umgebung) -> None:
    umgebung.feeds.bsi = ["[mittel] Beispiel: Lücke", "[niedrig] Beispiel: Fehler"]
    assert "Beispiel" not in umgebung.tag()
    assert umgebung.llm.abgeglichen == []


def test_failed_comparison_is_named_and_made_up_for(umgebung) -> None:
    """Until then the advisories are neither scored nor shown as ordinary news."""
    umgebung.feeds.news = ["A"]
    umgebung.feeds.bsi = ["[hoch] Beispiel: Eins", "[hoch] Beispiel: Zwei"]
    umgebung.repository.fehler = BestandNichtLesbarError("x")
    for tag in range(12):
        nachricht = umgebung.tag(tag) if (um(4, tag=tag).weekday() < 5) else nachricht
        assert "2 hohe BSI\\-Warnungen konnten nicht mit dem eigenen System abgeglichen werden" in nachricht
        assert "Beispiel" not in nachricht
    assert umgebung.llm.bewertet == ["A"]

    umgebung.repository.fehler = None
    nachricht = umgebung.tag(14)
    assert UEBERSCHRIFT in nachricht
    assert "Beispiel: Eins" in nachricht and "Beispiel: Zwei" in nachricht
    assert "abgeglichen" not in nachricht


def test_passing_failure_in_the_night_is_repaired_before_the_delivery(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke"]
    umgebung.repository.fehler = BestandNichtLesbarError("x")
    umgebung.runtime.vorbereiten(um(4))
    umgebung.repository.fehler = None
    nachricht = umgebung.tag()
    assert UEBERSCHRIFT in nachricht and "abgeglichen" not in nachricht


def test_lasting_failure_does_not_leave_the_preparation_to_the_delivery(umgebung) -> None:
    umgebung.feeds.bsi, umgebung.feeds.news = ["[hoch] Beispiel: Lücke"], ["A"]
    umgebung.repository.fehler = BestandNichtLesbarError("x")
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.llm.ausgefallen = True
    umgebung.runtime.zustellen(um(7))
    assert "Kurzfassung A" in umgebung.gesendet[0]


def test_unusable_answer_only_affects_its_own_advisory(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Eins", "[hoch] Beispiel: Zwei"]
    umgebung.llm.produkte_fehler = {"[hoch] Beispiel: Eins": LLMAntwortUngueltigError("x")}
    nachricht = umgebung.tag()
    assert "Beispiel: Zwei" in nachricht and "Beispiel: Eins" not in nachricht
    assert "1 hohe BSI\\-Warnung konnte nicht" in nachricht


def test_storage_error_costs_one_result_and_never_the_briefing(umgebung, monkeypatch) -> None:
    speichere = BriefingRepository.speichere_abgleich

    def defekt(self, artikel, ergebnis):
        if "Eins" in artikel.titel:
            raise sqlite3.OperationalError("database is locked")
        speichere(self, artikel, ergebnis)

    monkeypatch.setattr(BriefingRepository, "speichere_abgleich", defekt)
    umgebung.feeds.bsi = ["[hoch] Beispiel: Eins", "[hoch] Beispiel: Zwei"]
    nachricht = umgebung.tag()
    assert "Beispiel: Zwei" in nachricht and "1 hohe BSI\\-Warnung konnte nicht" in nachricht


@pytest.mark.parametrize("fehler", [None, LLMAntwortUngueltigError("x")])
def test_advisory_reported_before_the_scan_was_set_up_is_not_repeated(umgebung, fehler) -> None:
    """It was shown as news or, without a summary, named with its link."""
    scan = umgebung.runtime._erstelle_scan
    umgebung.runtime._erstelle_scan = lambda llm: None
    umgebung.llm.zusammenfassung_fehler = fehler
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke"]
    assert "Beispiel: Lücke" in umgebung.tag()
    umgebung.runtime._erstelle_scan = scan
    assert "Beispiel" not in umgebung.tag(1)
    assert umgebung.llm.abgeglichen == []


def test_advisory_sorted_out_before_the_scan_was_set_up_is_made_up_for(umgebung) -> None:
    scan = umgebung.runtime._erstelle_scan
    umgebung.runtime._erstelle_scan = lambda llm: None
    umgebung.feeds.bsi, umgebung.feeds.news = ["[hoch] Beispiel: Eins", "[hoch] Beispiel: Zwei"], list("ABCDE")
    umgebung.llm.scores = {"[hoch] Beispiel: Eins": 2}
    assert "Beispiel" not in umgebung.tag()
    umgebung.runtime._erstelle_scan = scan
    nachricht = umgebung.tag(1)
    assert "Beispiel: Eins" in nachricht and "Beispiel: Zwei" in nachricht


def test_known_match_survives_an_llm_outage_during_the_summaries(umgebung) -> None:
    umgebung.feeds.bsi, umgebung.feeds.news = ["[hoch] Beispiel: Lücke"], ["A"]
    umgebung.llm.zusammenfassung_fehler = LLMNichtErreichbarError("down")
    nachricht = umgebung.tag()
    assert len(umgebung.gesendet) == 1
    assert UEBERSCHRIFT in nachricht and "fehlt eine Zusammenfassung" in nachricht


def test_known_match_survives_an_llm_outage_during_scoring(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke"]
    umgebung.feeds.news = list("ABCDEFG")
    bewerte = umgebung.llm.bewerte_relevanz

    def falle_aus(titel, beschreibung):
        umgebung.llm.ausgefallen = True
        return bewerte(titel, beschreibung)

    umgebung.llm.bewerte_relevanz = falle_aus
    nachricht = umgebung.tag()
    assert len(umgebung.gesendet) == 1
    assert UEBERSCHRIFT in nachricht
    assert "7 Artikel konnten nicht bewertet werden" in nachricht


def test_without_a_repository_nothing_changes(umgebung) -> None:
    del umgebung.runtime._erstelle_scan
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke"]
    nachricht = umgebung.tag()
    assert UEBERSCHRIFT not in nachricht and "⭐ Relevanz 8/10" in nachricht
    assert umgebung.llm.abgeglichen == []


def test_outage_with_nothing_but_open_advisories_is_no_empty_day(umgebung) -> None:
    umgebung.feeds.bsi = ["[hoch] Fremdes: Lücke"]
    umgebung.llm.ausgefallen = True
    umgebung.runtime.vorbereiten(um(4))
    with pytest.raises(RuntimeError, match="LLM"):
        umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "konnte heute nicht erstellt werden" in umgebung.gesendet[0]


def test_open_advisory_is_no_candidate_that_hides_an_outage(umgebung) -> None:
    """It was scored before the scan was set up, but its briefing was never delivered."""
    scan = umgebung.runtime._erstelle_scan
    umgebung.runtime._erstelle_scan = lambda llm: None
    umgebung.feeds.bsi = ["[hoch] Beispiel: Lücke"]
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime._erstelle_scan = scan
    umgebung.repository.fehler = BestandNichtLesbarError("x")
    umgebung.feeds.news = list("ABCDEFG")
    umgebung.llm.ausgefallen = True
    umgebung.runtime.vorbereiten(um(4, tag=1))
    umgebung.runtime.vorbereiten(um(6, 45, tag=1))
    umgebung.runtime.zustellen(um(7, tag=1))
    assert "konnte heute nicht erstellt werden" in umgebung.gesendet[0]

    umgebung.repository.fehler, umgebung.llm.ausgefallen = None, False
    nachricht = umgebung.tag(2)
    assert UEBERSCHRIFT in nachricht and "Beispiel: Lücke" in nachricht


# --- Storage, limits and rules ---


@pytest.fixture
def repos(tmp_path):
    connection = create_connection(tmp_path / "test.db")
    yield ArtikelRepository(connection), BriefingRepository(connection)
    connection.close()


def _artikel(i: int, titel: str, eingegangen_am: datetime = NOW) -> Artikel:
    return Artikel.eingegangen(Quelle.BSI, f"https://bsi.example/{i}", titel, NOW, eingegangen_am)


def test_the_age_only_matters_for_advisories_that_were_already_sorted_out(repos) -> None:
    artikel_repo, repo = repos
    for i, (tage, status) in enumerate([
        (6, ArtikelStatus.VERWORFEN), (8, ArtikelStatus.VERWORFEN),
        (8, ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT), (30, ArtikelStatus.EINGEGANGEN),
    ]):
        artikel = _artikel(i, f"[hoch] Beispiel {i}", NOW - timedelta(days=tage))
        artikel_repo.speichere(replace(artikel, status=status))
    llm = LLM()
    scan = BetroffenheitService(Repository(), llm, Details())
    assert HoheWarnungenService(repo, scan).gleiche_ab(NOW) == Abgleich()
    assert sorted(llm.abgeglichen) == ["[hoch] Beispiel 0", "[hoch] Beispiel 3"]


def test_advisory_sorted_out_earlier_does_not_expire_after_a_failed_comparison(repos) -> None:
    artikel_repo, repo = repos
    for i, status in enumerate([
        ArtikelStatus.VERWORFEN, ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT, ArtikelStatus.BEWERTET,
    ]):
        artikel_repo.speichere(
            replace(_artikel(i, f"[hoch] Beispiel {i}"), status=status, relevanz_score=RelevanzScore(7)),
        )
    repository = Repository()
    repository.fehler = BestandNichtLesbarError("x")
    service = HoheWarnungenService(repo, BetroffenheitService(repository, LLM(), Details()))
    assert len(service.gleiche_ab(NOW).ausstehend) == 3
    assert repo.kandidaten() == []
    repository.fehler = None
    assert service.gleiche_ab(NOW + timedelta(days=60)) == Abgleich()
    assert len(repo.kandidaten()) == 3


@pytest.mark.parametrize(("status", "genannt", "offen"), [
    ("versendet", "https://bsi.example/1", False), ("versand_laeuft", "https://bsi.example/1", False),
    ("verfallen", "https://bsi.example/1", True), ("versendet", "https://bsi.example/12", True),
])
def test_only_a_delivered_link_counts_as_reported(repos, status, genannt, offen) -> None:
    artikel_repo, repo = repos
    artikel = replace(_artikel(1, "[hoch] Beispiel"), status=ArtikelStatus.VERWORFEN)
    artikel_repo.speichere(artikel)
    repo.erstelle(MONTAG, [], (), f"Hinweis:\n– [hoch] Beispiel: {genannt}\n– und 2 weitere")
    repo._connection.execute("UPDATE briefing SET status = ?", (status,))
    assert [a.id for a in repo.nicht_abgeglichene_warnungen(NOW)] == ([artikel.id] if offen else [])


def test_critical_warnings_come_first_and_the_rest_follows_the_next_day(repos) -> None:
    artikel_repo, repo = repos
    for i in range(30):
        artikel_repo.speichere(_artikel(i, f"[hoch] Beispiel {i:02}" + "W" * 90))
        artikel_repo.speichere(
            _artikel(100 + i, f"[kritisch] {i:02}" + "W" * 90, NOW + timedelta(hours=1))
            .bewerte(RelevanzScore(10)),
        )
    llm = LLM()
    scan = BetroffenheitService(Repository(), llm, Details())
    HoheWarnungenService(repo, scan).gleiche_ab(NOW)
    gemeldet: dict[Artikel, int] = {}
    for tag in range(6):
        datum = MONTAG + timedelta(days=tag)
        BriefingService(repo, llm, scan).erstelle(datum)
        _, text, eintraege = repo.lade(datum)
        warnungen = repo.warnungen(datum)
        assert not gemeldet.keys() & set(warnungen)
        gemeldet |= {a: tag for a in warnungen}
        nachricht = formatiere_briefing(datum, text, eintraege, warnungen, repo.betroffenheit(datum))
        assert sichtbare_laenge(nachricht) <= 4000
        assert ("weitere wichtige BSI-Warnung" in text) == (len(gemeldet) < 60)
    tage_kritisch = {tag for a, tag in gemeldet.items() if a.ist_kritische_warnung()}
    tage_hoch = {tag for a, tag in gemeldet.items() if a.ist_hohe_warnung()}
    assert max(tage_kritisch) <= min(tage_hoch) < max(tage_hoch)


@pytest.mark.parametrize("status", [
    ArtikelStatus.EINGEGANGEN, ArtikelStatus.BEWERTET, ArtikelStatus.VERWORFEN,
    ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT,
])
def test_priority_makes_an_unreported_advisory_a_candidate(status) -> None:
    artikel = replace(_artikel(1, "[hoch] X"), status=status, relevanz_score=RelevanzScore(3))
    vorrangig = artikel.vorrangig_einstufen()
    assert (vorrangig.status, vorrangig.relevanz_score) == (ArtikelStatus.BEWERTET, RelevanzScore(10))


def test_priority_is_refused_for_reported_and_other_articles() -> None:
    for artikel in (
        replace(_artikel(1, "[hoch] X"), status=ArtikelStatus.IM_BRIEFING), _artikel(2, "[mittel] X"),
    ):
        for uebergang in (artikel.vorrangig_einstufen, artikel.zurueckstellen):
            with pytest.raises(UngueltigerZustandsuebergangError):
                uebergang()
