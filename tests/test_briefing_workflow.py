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
from cio_info_agent.application.services.briefing_format import formatiere_briefing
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
    assert formatiere_briefing(hinweis, entries).count("nicht aufgenommen") == (1 if zeile else 0)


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
    assert "und 14 weitere" in hinweis
    # Articles that are only counted were not delivered and stay candidates.
    assert len(artikel_repo.lies_alle_mit_status(ArtikelStatus.BEWERTET)) == 14
    # Telegram counts the text after parsing: without link targets and escapes.
    sichtbar = re.sub(r"\]\(https?://[^)]*\)", "]", formatiere_briefing(hinweis, entries))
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
    formatted = formatiere_briefing(text, entries)
    assert "1\\. [Artikel 1](https://example.com/1)" in formatted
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
    assert sent == ["Kein relevantes Briefing heute\\."]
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
