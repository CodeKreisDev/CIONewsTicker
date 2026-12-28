"""Integration tests for persisted briefings and delivery idempotency."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from telegram.error import TimedOut

from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError, LLMNichtErreichbarError,
)
from cio_info_agent.application.services.briefing_format import formatiere_briefing, sichtbare_laenge
from cio_info_agent.application.services.briefing_service import BriefingEintrag, BriefingService
from cio_info_agent.application.services.ingestion_service import IngestionErgebnis
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore
from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.runtime import Runtime

DATE = date(2026, 11, 30)
NOW = datetime(2026, 11, 30, 6, tzinfo=timezone.utc)


class FakeLLM:
    def fasse_zusammen(self, titel: str, beschreibung: str) -> tuple[str, str]:
        return "Enterprise IT & Cyber", f"Zusammenfassung {titel}"


def insert(repo: ArtikelRepository, i: int, score: int = 8) -> Artikel:
    artikel = Artikel.eingegangen(
        Quelle.CIO_COM, f"https://example.com/{i}", f"Artikel {i}",
        NOW, NOW + timedelta(minutes=i), "Text",
    ).bewerte(RelevanzScore(score))
    repo.speichere(artikel)
    return artikel


def test_synthese_is_atomic_and_persistent(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo = ArtikelRepository(connection)
    kandidaten = [insert(artikel_repo, i) for i in range(6)]
    repo = BriefingRepository(connection)
    assert BriefingService(repo, FakeLLM()).erstelle(DATE)
    assert not BriefingService(repo, FakeLLM()).erstelle(DATE)
    state, _, entries = repo.lade(DATE)
    assert state == "bereit"
    assert [e.artikel.titel for e in entries] == [f"Artikel {i}" for i in (5, 4, 3, 2, 1)]
    assert artikel_repo.lies(kandidaten[0].id).status == ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT
    assert repo.artikel_fuer_datum(DATE) == []
    assert repo.beanspruche(DATE)
    assert not repo.beanspruche(DATE)
    # The CIO may already see the briefing while its delivery is uncertain.
    assert len(repo.artikel_fuer_datum(DATE)) == 5
    repo.versendet(DATE, NOW)
    assert len(repo.artikel_fuer_datum(DATE)) == 5
    connection.close()


class TeilweiseLLM(FakeLLM):
    """Fails for the given titles and counts all calls."""

    def __init__(self, fehler: dict[str, Exception | tuple[str, str]]) -> None:
        self.fehler = fehler
        self.aufrufe: list[str] = []

    def fasse_zusammen(self, titel: str, beschreibung: str) -> tuple[str, str]:
        self.aufrufe.append(titel)
        ergebnis = self.fehler.get(titel) or super().fasse_zusammen(titel, beschreibung)
        if isinstance(ergebnis, Exception):
            raise ergebnis
        return ergebnis


@pytest.fixture
def repos(tmp_path):
    connection = create_connection(tmp_path / "test.db")
    yield ArtikelRepository(connection), BriefingRepository(connection)
    connection.close()


def test_outage_for_all_summaries_leaves_candidates_unchanged(repos) -> None:
    artikel_repo, repo = repos
    kandidat = insert(artikel_repo, 1)
    llm = TeilweiseLLM({"Artikel 1": LLMNichtErreichbarError("x")})
    with pytest.raises(RuntimeError, match="summarised"):
        BriefingService(repo, llm).erstelle(DATE)
    assert not repo.existiert_fuer_datum(DATE)
    assert artikel_repo.lies(kandidat.id).status == ArtikelStatus.BEWERTET


def test_only_unusable_summaries_give_a_briefing_that_names_the_articles(repos) -> None:
    artikel_repo, repo = repos
    kandidat = insert(artikel_repo, 1)
    llm = TeilweiseLLM({"Artikel 1": LLMAntwortUngueltigError("x")})
    assert BriefingService(repo, llm).erstelle(DATE)
    _, text, entries = repo.lade(DATE)
    assert entries == []
    assert text == (
        "Hinweis: Für folgende Artikel fehlt eine Zusammenfassung:\n"
        "– Artikel 1: https://example.com/1"
    )
    assert artikel_repo.lies(kandidat.id).status == ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT


@pytest.mark.parametrize("fehler", [
    LLMNichtErreichbarError("x"),
    LLMAntwortUngueltigError("x"),
    ("unbekannt", "Text"),
    ("Enterprise IT & Cyber", " "),
    ("Enterprise IT & Cyber", "x" * 301),
], ids=["unreachable", "invalid", "category", "blank", "too-long"])
def test_failed_summary_skips_only_that_article_and_names_it(repos, fehler) -> None:
    artikel_repo, repo = repos
    kandidaten = [insert(artikel_repo, i) for i in range(5)]
    BriefingService(repo, TeilweiseLLM({"Artikel 3": fehler})).erstelle(DATE)
    _, hinweis, entries = repo.lade(DATE)
    assert [e.artikel.titel for e in entries] == [f"Artikel {i}" for i in (4, 2, 1, 0)]
    assert "Artikel 3" in hinweis and "https://example.com/3" in hinweis
    assert "weitere" not in hinweis
    # Its link was delivered, so it must not be reported again.
    assert artikel_repo.lies(kandidaten[3].id).status == ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT


def test_next_ranked_candidate_replaces_a_skipped_article(repos) -> None:
    artikel_repo, repo = repos
    kandidaten = [insert(artikel_repo, i) for i in range(8)]
    llm = TeilweiseLLM({"Artikel 6": LLMAntwortUngueltigError("x")})
    BriefingService(repo, llm).erstelle(DATE)
    _, hinweis, entries = repo.lade(DATE)
    assert [e.artikel.titel for e in entries] == [f"Artikel {i}" for i in (7, 5, 4, 3, 2)]
    assert len(llm.aufrufe) == 6
    for i in (0, 1, 6):
        assert artikel_repo.lies(kandidaten[i].id).status == ArtikelStatus.QUALIFIZIERT_NICHT_AUSGEWAEHLT
    assert "2 weitere relevante Artikel wurden nicht aufgenommen." in hinweis


@pytest.mark.parametrize(("anzahl", "zeile"), [
    (5, None),
    (6, "1 weiterer relevanter Artikel wurde nicht aufgenommen."),
    (7, "2 weitere relevante Artikel wurden nicht aufgenommen."),
])
def test_briefing_mentions_relevant_articles_beyond_the_top_five(repos, anzahl, zeile) -> None:
    artikel_repo, repo = repos
    for i in range(anzahl):
        insert(artikel_repo, i)
    BriefingService(repo, FakeLLM()).erstelle(DATE)
    _, hinweis, entries = repo.lade(DATE)
    assert hinweis == (zeile or "")
    assert formatiere_briefing(DATE, hinweis, entries).count("nicht aufgenommen") == (1 if zeile else 0)


def test_llm_outage_during_synthesis_stops_early_and_keeps_the_rest(repos) -> None:
    artikel_repo, repo = repos
    for i in range(12):
        insert(artikel_repo, i)
    llm = TeilweiseLLM({f"Artikel {i}": LLMNichtErreichbarError("x") for i in range(11)})
    BriefingService(repo, llm).erstelle(DATE)
    _, hinweis, entries = repo.lade(DATE)
    assert [e.artikel.titel for e in entries] == ["Artikel 11"]
    assert len(llm.aufrufe) == 6
    # Five articles were named with their link, six were never tried.
    assert len(artikel_repo.lies_alle_mit_status(ArtikelStatus.BEWERTET)) == 6
    assert "6 weitere relevante Artikel" in hinweis


def test_outage_during_synthesis_stores_nothing_before_the_last_attempt(repos) -> None:
    artikel_repo, repo = repos
    for i in range(3):
        insert(artikel_repo, i)
    llm = TeilweiseLLM({"Artikel 1": LLMNichtErreichbarError("x")})
    assert not BriefingService(repo, llm).erstelle(DATE, letzter_versuch=False)
    assert not repo.existiert_fuer_datum(DATE)
    assert len(artikel_repo.lies_alle_mit_status(ArtikelStatus.BEWERTET)) == 3


def test_full_briefing_is_stored_early_despite_an_unreachable_summary(repos) -> None:
    artikel_repo, repo = repos
    for i in range(6):
        insert(artikel_repo, i)
    llm = TeilweiseLLM({"Artikel 5": LLMNichtErreichbarError("x")})
    assert BriefingService(repo, llm).erstelle(DATE, letzter_versuch=False)
    assert len(repo.lade(DATE)[2]) == 5


def test_many_skipped_articles_still_fit_into_one_telegram_message(repos) -> None:
    artikel_repo, repo = repos
    fehler = {}
    for i in range(20):
        titel = f"{i:02}" + "T" * 300
        artikel_repo.speichere(Artikel.eingegangen(
            Quelle.BSI, f"https://example.com/{i}/" + "a" * 990, titel,
            NOW, NOW + timedelta(minutes=i),
        ).bewerte(RelevanzScore(8)))
        fehler[titel] = (
            LLMAntwortUngueltigError("x") if i >= 5 else ("Real Estate & ESG", "z" * 300)
        )
    BriefingService(repo, TeilweiseLLM(fehler)).erstelle(
        DATE, True, "Hinweis: 100 Artikel konnten nicht bewertet werden.",
    )
    _, hinweis, entries = repo.lade(DATE)
    assert len(entries) == 5
    assert "und 15 weitere" in hinweis
    # Articles that are only counted were not delivered and stay candidates.
    assert len(artikel_repo.lies_alle_mit_status(ArtikelStatus.BEWERTET)) == 15
    # Telegram counts the text after parsing: without link targets and escapes.
    sichtbar = re.sub(r"\]\(https?://[^)]*\)", "]", formatiere_briefing(DATE, hinweis, entries))
    assert len(sichtbar.replace("\\", "")) <= 4096


def test_second_briefing_for_the_same_date_changes_nothing(repos) -> None:
    artikel_repo, repo = repos
    kandidat = insert(artikel_repo, 1)
    assert repo.erstelle(DATE, [], (), "Erste Nachricht")
    eintrag = BriefingEintrag(kandidat.ins_briefing_aufnehmen(), "Enterprise IT & Cyber", "Text")
    assert not repo.erstelle(DATE, [eintrag], (), "")
    assert repo.lade(DATE) == ("bereit", "Erste Nachricht", [])
    assert artikel_repo.lies(kandidat.id).status == ArtikelStatus.BEWERTET


def test_only_a_claimed_briefing_can_be_released(repos) -> None:
    _, repo = repos
    repo.erstelle(DATE, [], (), "Leer")
    with pytest.raises(RuntimeError):
        repo.freigeben(DATE)
    repo.beanspruche(DATE)
    repo.freigeben(DATE)
    assert repo.beanspruche(DATE)
    repo.versendet(DATE, NOW)
    with pytest.raises(RuntimeError):
        repo.freigeben(DATE)


def test_missing_article_rolls_back_entire_briefing(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo = ArtikelRepository(connection)
    kandidat = insert(artikel_repo, 1)
    repo = BriefingRepository(connection)
    auswahl = kandidat.ins_briefing_aufnehmen()
    with pytest.raises(RuntimeError):
        repo.erstelle(
            DATE,
            [BriefingEintrag(auswahl, "Enterprise IT & Cyber", "Text"),
             BriefingEintrag(replace(auswahl, id=ArtikelId("missing")), "Enterprise IT & Cyber", "Text")],
            (), "",
        )
    assert not repo.existiert_fuer_datum(DATE)
    assert artikel_repo.lies(kandidat.id).status == ArtikelStatus.BEWERTET
    connection.close()


def test_escaped_formatting_and_numbering(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo = ArtikelRepository(connection)
    insert(artikel_repo, 1)
    repo = BriefingRepository(connection)
    BriefingService(repo, FakeLLM()).erstelle(DATE)
    _, text, entries = repo.lade(DATE)
    formatted = formatiere_briefing(DATE, text, entries)
    assert "*1\\. [Artikel 1](https://example.com/1)*" in formatted
    assert "Enterprise IT & Cyber" in formatted
    assert "Zusammenfassung Artikel 1" in formatted
    connection.close()


def test_delivery_is_sent_once_and_weekends_are_skipped(tmp_path) -> None:
    db = tmp_path / "test.db"
    connection = create_connection(db)
    repo = BriefingRepository(connection)
    repo.erstelle(DATE, [], (), "Kein relevantes Briefing heute.")
    connection.close()
    runtime = Runtime(AppConfig("token", "123", "key"), db, "fake")
    sent = []

    async def send(message: str) -> None:
        sent.append(message)

    runtime._sende = send
    runtime.zustellen(NOW)
    runtime.zustellen(NOW)
    runtime.zustellen(datetime(2026, 11, 29, 6, tzinfo=timezone.utc))
    assert len(sent) == 1
    assert sent[0].endswith("\n\nℹ️ Kein relevantes Briefing heute\\.")
    connection = create_connection(db)
    assert BriefingRepository(connection).lade(DATE)[0] == "versendet"
    connection.close()


def test_ambiguous_delivery_is_not_retried(tmp_path) -> None:
    db = tmp_path / "test.db"
    runtime = Runtime(AppConfig("token", "123", "key"), db, "fake")
    sent = []

    async def send(message: str) -> None:
        sent.append(message)
        raise TimedOut()

    runtime._sende = send
    runtime.zustellen(NOW)
    runtime.zustellen(NOW)
    assert len(sent) == 1
    connection = create_connection(db)
    assert BriefingRepository(connection).lade(DATE)[0] == "versand_laeuft"
    connection.close()


def test_daily_pipeline_and_persisted_briefing_end_to_end(tmp_path, monkeypatch) -> None:
    import cio_info_agent.infrastructure.runtime as module

    db = tmp_path / "test.db"
    connection = create_connection(db)
    artikel_repo = ArtikelRepository(connection)
    kandidat = Artikel.eingegangen(
        Quelle.BSI, "https://example.com/security", "Security",
        NOW, NOW, "A security advisory.",
    )
    artikel_repo.speichere(kandidat)
    connection.close()

    class FakeIngestion:
        def __init__(self, *args) -> None:
            pass

        def ingestiere_alle_quellen(self) -> IngestionErgebnis:
            return IngestionErgebnis()

    class PipelineLLM(FakeLLM):
        def __init__(self, *args, **kwargs) -> None:
            pass

        def bewerte_relevanz(self, titel: str, beschreibung: str) -> int:
            return 9

    monkeypatch.setattr(module, "IngestionService", FakeIngestion)
    monkeypatch.setattr(module, "OpenAILLMAdapter", PipelineLLM)
    runtime = Runtime(AppConfig("token", "123", "key"), db, "fake")
    sent = []

    async def send(message: str) -> None:
        sent.append(message)

    runtime._sende = send
    runtime.vorbereiten(NOW)
    runtime.zustellen(NOW)
    connection = create_connection(db)
    repo = BriefingRepository(connection)
    assert repo.artikel_fuer_datum(DATE)[0].id == kandidat.id
    assert "Security" in sent[0]
    assert "Zusammenfassung Security" in sent[0]
    connection.close()


def test_partial_feed_and_scoring_failures_are_visible_in_delivered_briefing(
    tmp_path, monkeypatch,
) -> None:
    import cio_info_agent.infrastructure.runtime as module

    db = tmp_path / "test.db"
    connection = create_connection(db)
    artikel_repo = ArtikelRepository(connection)
    for i in range(2):
        artikel_repo.speichere(Artikel.eingegangen(
            Quelle.BSI, f"https://example.com/{i}", str(i), NOW, NOW, "Text",
        ))
    connection.close()

    class PartialIngestion:
        def __init__(self, *args):
            pass

        def ingestiere_alle_quellen(self):
            return IngestionErgebnis(fehlgeschlagene_quellen=[Quelle.BSI])

    class PartialLLM(FakeLLM):
        def __init__(self, *args, **kwargs):
            pass

        def bewerte_relevanz(self, titel, beschreibung):
            if titel == "0":
                raise LLMNichtErreichbarError("failed")
            return 8

    monkeypatch.setattr(module, "IngestionService", PartialIngestion)
    monkeypatch.setattr(module, "OpenAILLMAdapter", PartialLLM)
    runtime = Runtime(AppConfig("token", "123", "key"), db, "fake")
    sent = []

    async def send(message):
        sent.append(message)

    runtime._sende = send
    runtime.vorbereiten(NOW)
    runtime.zustellen(NOW)
    assert "1 Quelle war nicht erreichbar" in sent[0]
    assert "1 Artikel konnte nicht bewertet" in sent[0]
    assert "Zusammenfassung 1" in sent[0]


def _warnung(repo: ArtikelRepository, i: int, titel: str = "") -> Artikel:
    artikel = Artikel.eingegangen(
        Quelle.BSI, f"https://bsi.example/{i}", titel or f"[NEU] [kritisch] Warnung {i}",
        NOW + timedelta(minutes=i), NOW,
    ).bewerte(RelevanzScore(10))
    repo.speichere(artikel)
    return artikel


def test_critical_warnings_do_not_take_slots_from_the_news(repos) -> None:
    artikel_repo, repo = repos
    for i in range(6):
        insert(artikel_repo, i)
        _warnung(artikel_repo, i)
    llm = TeilweiseLLM({})
    assert BriefingService(repo, llm).erstelle(DATE)
    _, text, entries = repo.lade(DATE)
    assert [e.artikel.titel for e in entries] == [f"Artikel {i}" for i in (5, 4, 3, 2, 1)]
    assert [a.link for a in repo.warnungen(DATE)] == [f"https://bsi.example/{i}" for i in (5, 4, 3, 2, 1, 0)]
    assert {a.status for a in repo.warnungen(DATE)} == {ArtikelStatus.IM_BRIEFING}
    assert text == "1 weiterer relevanter Artikel wurde nicht aufgenommen."
    assert not any("Warnung" in titel for titel in llm.aufrufe)

    assert repo.warnungen_fuer_datum(DATE) == []
    repo.beanspruche(DATE)
    assert len(repo.warnungen_fuer_datum(DATE)) == 6
    # The next briefing does not repeat them.
    assert BriefingService(repo, llm).erstelle(DATE + timedelta(days=1))
    assert repo.warnungen(DATE + timedelta(days=1)) == []


def test_only_critical_warnings_do_not_claim_that_nothing_is_relevant(repos) -> None:
    artikel_repo, repo = repos
    _warnung(artikel_repo, 1)
    BriefingService(repo, FakeLLM()).erstelle(DATE)
    assert repo.lade(DATE)[1] == (
        "Keine weiteren relevanten Nachrichten heute. Die verfügbaren Nachrichtenquellen wurden geprüft."
    )


def test_warnings_beyond_the_message_limit_follow_in_the_next_briefing(repos) -> None:
    artikel_repo, repo = repos
    fehler = {}
    for i in range(20):
        titel = f"{i:02}" + "T" * 300
        artikel_repo.speichere(Artikel.eingegangen(
            Quelle.HEISE, f"https://example.com/{i}/" + "a" * 990, titel, NOW, NOW + timedelta(minutes=i),
        ).bewerte(RelevanzScore(8)))
        if i >= 5:
            fehler[titel] = LLMAntwortUngueltigError("x")
        else:
            fehler[titel] = ("Real Estate & ESG", "z" * 300)
        _warnung(artikel_repo, i, f"[NEU] [kritisch] {i:02}" + "W" * 200)
    service = BriefingService(repo, TeilweiseLLM(fehler))
    gemeldet: list[str] = []
    for tag in range(8):
        datum = DATE + timedelta(days=tag)
        service.erstelle(datum, True, "Hinweis: 100 Artikel konnten nicht bewertet werden.")
        _, hinweis, entries = repo.lade(datum)
        warnungen = repo.warnungen(datum)
        gemeldet += [a.link for a in warnungen]
        offen = 20 - len(gemeldet)
        assert ("weitere kritische BSI-Warnung" in hinweis) == (offen > 0)
        nachricht = formatiere_briefing(datum, hinweis, entries, warnungen)
        assert sichtbare_laenge(nachricht) <= 4096
        assert warnungen or not offen
    assert len(gemeldet) == len(set(gemeldet)) == 20


def _lange_warnung(
    repo: ArtikelRepository, i: int, eingegangen_am: datetime = NOW,
    veroeffentlicht_am: datetime | None = None,
) -> Artikel:
    artikel = Artikel.eingegangen(
        Quelle.BSI, f"https://bsi.example/{i}", f"[NEU] [kritisch] {i:03}" + "😀" * 100,
        veroeffentlicht_am or NOW + timedelta(minutes=i), eingegangen_am,
    ).bewerte(RelevanzScore(10))
    repo.speichere(artikel)
    return artikel


def test_warnings_use_all_the_space_that_the_news_leave(repos) -> None:
    artikel_repo, repo = repos
    fehler = {}
    for i in range(5):
        titel = f"{i}" + "😀" * 100
        artikel_repo.speichere(Artikel.eingegangen(
            Quelle.HEISE, f"https://example.com/{i}", titel, NOW, NOW,
        ).bewerte(RelevanzScore(8)))
        fehler[titel] = ("Enterprise IT & Cyber", "ä" * 300)
    for i in range(60):
        _lange_warnung(artikel_repo, i)
    service = BriefingService(repo, TeilweiseLLM(fehler))
    laengen = []
    for tag in range(2):
        datum = DATE + timedelta(days=tag)
        service.erstelle(datum, True, "Hinweis: 100 Artikel konnten nicht bewertet werden.")
        _, text, entries = repo.lade(datum)
        laengen.append(sichtbare_laenge(formatiere_briefing(datum, text, entries, repo.warnungen(datum))))
    # Another warning of about 105 units would not have fitted.
    assert all(3880 < laenge <= 4000 for laenge in laengen)
    assert len(repo.warnungen(DATE + timedelta(days=1))) > len(repo.warnungen(DATE)) > 10


def test_many_short_warnings_stay_below_the_link_limit_of_telegram(repos) -> None:
    artikel_repo, repo = repos
    for i in range(60):
        _warnung(artikel_repo, i, f"[kritisch] {i}")
    BriefingService(repo, FakeLLM()).erstelle(DATE)
    assert len(repo.warnungen(DATE)) == 40
    assert "20 weitere kritische BSI-Warnungen folgen in den nächsten Briefings." in repo.lade(DATE)[1]


def test_held_back_warnings_come_before_newer_ones(repos) -> None:
    artikel_repo, repo = repos
    service = BriefingService(repo, FakeLLM())
    for i in range(50):
        _lange_warnung(artikel_repo, i)
    service.erstelle(DATE)
    zuerst = {a.id for a in repo.warnungen(DATE)}
    offen = [a.id for a in artikel_repo.lies_alle_mit_status(ArtikelStatus.BEWERTET)]
    assert 0 < len(offen) < 38
    for i in range(100, 150):
        # Published earlier, but received later than the held-back ones.
        _lange_warnung(artikel_repo, i, NOW + timedelta(days=1), NOW - timedelta(minutes=i))
    service.erstelle(DATE + timedelta(days=1))
    danach = repo.warnungen(DATE + timedelta(days=1))
    assert set(offen) <= {a.id for a in danach}
    assert not zuerst & {a.id for a in danach}
    # Within the block the latest received warning is on top.
    assert [a.eingegangen_am for a in danach] == sorted(
        (a.eingegangen_am for a in danach), reverse=True,
    )


def test_bsi_advisories_do_not_end_the_retries_for_other_news(repos) -> None:
    artikel_repo, repo = repos
    insert(artikel_repo, 1)
    for i in range(6):
        artikel_repo.speichere(Artikel.eingegangen(
            Quelle.BSI, f"https://bsi.example/{i}", f"[NEU] [hoch] Meldung {i}", NOW, NOW,
        ).bewerte(RelevanzScore(8)))
    llm = TeilweiseLLM({"Artikel 1": LLMNichtErreichbarError("x")})
    assert not BriefingService(repo, llm).erstelle(DATE, letzter_versuch=False)
    llm.fehler.clear()
    assert BriefingService(repo, llm).erstelle(DATE, letzter_versuch=False)
    titel = [e.artikel.titel for e in repo.lade(DATE)[2]]
    assert len(titel) == 5
    assert titel[0] == "Artikel 1"
