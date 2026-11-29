"""Integration tests for persisted briefings and delivery idempotency."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from telegram.error import TimedOut

from cio_info_agent.application.services.briefing_format import formatiere_briefing
from cio_info_agent.application.services.briefing_service import BriefingService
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
    repo.versendet(DATE, NOW)
    assert len(repo.artikel_fuer_datum(DATE)) == 5
    assert repo.bereits_gemeldet(kandidaten[5], NOW + timedelta(hours=23))
    assert not repo.bereits_gemeldet(kandidaten[5], NOW + timedelta(hours=24))
    connection.close()


def test_reingestion_opens_a_new_cycle_only_after_exactly_24_hours(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo = ArtikelRepository(connection)
    kandidat = insert(artikel_repo, 1)
    repo = BriefingRepository(connection)
    BriefingService(repo, FakeLLM()).erstelle(DATE)
    assert repo.wiederaufnehmen(kandidat.id, NOW + timedelta(days=2)) is None
    assert repo.beanspruche(DATE)
    assert repo.wiederaufnehmen(kandidat.id, NOW + timedelta(days=2)) is None
    repo.versendet(DATE, NOW)
    assert repo.wiederaufnehmen(kandidat.id, NOW + timedelta(hours=24, microseconds=-1)) is None
    reactivated = repo.wiederaufnehmen(kandidat.id, NOW + timedelta(hours=24))
    assert reactivated is not None
    assert reactivated.status == ArtikelStatus.EINGEGANGEN
    assert reactivated.relevanz_score is None
    assert reactivated.id == kandidat.id
    assert repo.wiederaufnehmen(kandidat.id, NOW + timedelta(hours=25)) is None
    connection.close()


def test_synthesis_failure_leaves_candidates_unchanged(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo = ArtikelRepository(connection)
    kandidat = insert(artikel_repo, 1)
    repo = BriefingRepository(connection)

    class BadLLM:
        def fasse_zusammen(self, titel: str, beschreibung: str) -> tuple[str, str]:
            return "invalid", "text"

    with pytest.raises(ValueError):
        BriefingService(repo, BadLLM()).erstelle(DATE)
    assert not repo.existiert_fuer_datum(DATE)
    assert artikel_repo.lies(kandidat.id).status == ArtikelStatus.BEWERTET
    connection.close()


def test_missing_article_rolls_back_entire_briefing(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo = ArtikelRepository(connection)
    kandidat = insert(artikel_repo, 1)
    repo = BriefingRepository(connection)
    auswahl = kandidat.ins_briefing_aufnehmen()
    from cio_info_agent.application.services.briefing_service import BriefingEintrag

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


def test_all_feeds_down_is_reported_as_outage_not_normal_empty(tmp_path, monkeypatch) -> None:
    import cio_info_agent.infrastructure.runtime as module

    class FailedIngestion:
        def __init__(self, *args) -> None:
            pass

        def ingestiere_alle_quellen(self) -> IngestionErgebnis:
            return IngestionErgebnis(fehlgeschlagene_quellen=list(module.QUELLEN_FEED_URLS))

    class FakeOpenAI:
        def __init__(self, *args, **kwargs) -> None:
            pass

    monkeypatch.setattr(module, "IngestionService", FailedIngestion)
    monkeypatch.setattr(module, "OpenAILLMAdapter", FakeOpenAI)
    db = tmp_path / "test.db"
    runtime = Runtime(AppConfig("token", "123", "key"), db, "fake")
    runtime.vorbereiten(NOW)
    connection = create_connection(db)
    state, text, entries = BriefingRepository(connection).lade(DATE)
    assert state == "bereit"
    assert entries == []
    assert "Alle Nachrichtenquellen waren nicht erreichbar" in text
    connection.close()


def test_partial_feed_and_scoring_failures_are_visible_in_delivered_briefing(
    tmp_path, monkeypatch,
) -> None:
    import cio_info_agent.infrastructure.runtime as module
    from cio_info_agent.application.ports.llm_port import LLMNichtErreichbarError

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
    assert "1 Quellen waren nicht erreichbar" in sent[0]
    assert "1 Artikel konnten nicht bewertet" in sent[0]
    assert "Zusammenfassung 1" in sent[0]
