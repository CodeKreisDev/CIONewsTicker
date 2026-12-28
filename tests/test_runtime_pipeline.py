"""Behaviour of the scheduled pipeline when feeds, LLM or Telegram fail.

On every weekday the CIO gets exactly one message, and a repeated delivery
attempt never causes further LLM calls.
"""

from __future__ import annotations

import functools
from datetime import date, datetime, timedelta, timezone
from threading import Event, Thread

import httpx
import pytest
from telegram import Bot
from telegram.error import (
    BadRequest, ChatMigrated, Forbidden, InvalidToken, NetworkError, RetryAfter, TimedOut,
)
from telegram.request import HTTPXRequest

import cio_info_agent.application.services.ingestion_service as ingestion_module
import cio_info_agent.infrastructure.runtime as module
from cio_info_agent.application.ports.feed_port import FeedEintrag, FeedNichtErreichbarError
from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError, LLMNichtErreichbarError,
)
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime

MONTAG = date(2026, 11, 30)
FEHLERNACHRICHT = "Das Briefing konnte heute nicht erstellt werden\\. Bitte prüfe den Systembetrieb\\."


def um(stunde: int, minute: int = 0, tag: date = MONTAG) -> datetime:
    return datetime(tag.year, tag.month, tag.day, stunde, minute, tzinfo=BERLIN)


class Feeds:
    def __init__(self) -> None:
        self.eintraege: list[FeedEintrag] = []
        self.ausgefallen = False
        self.abrufe = 0

    def lies_eintraege(self, feed_url: str) -> list[FeedEintrag]:
        self.abrufe += 1
        if self.ausgefallen:
            raise FeedNichtErreichbarError("down")
        return self.eintraege if feed_url == module.QUELLEN_FEED_URLS[Quelle.CIO_COM] else []


class LLM:
    def __init__(self) -> None:
        self.scores: dict[str, int | Exception] = {}
        self.zusammenfassung_fehler: Exception | None = None
        self.nicht_zusammenfassbar: set[str] = set()
        self.ausfall_bei_aufruf = range(0)
        self.aufrufe = 0

    def _zaehle_aufruf(self) -> None:
        self.aufrufe += 1
        if self.aufrufe in self.ausfall_bei_aufruf:
            raise LLMNichtErreichbarError("down")

    def bewerte_relevanz(self, titel: str, beschreibung: str) -> int:
        self._zaehle_aufruf()
        score = self.scores.get(titel, 8)
        if isinstance(score, Exception):
            raise score
        return score

    def fasse_zusammen(self, titel: str, beschreibung: str) -> tuple[str, str]:
        self._zaehle_aufruf()
        if self.zusammenfassung_fehler:
            raise self.zusammenfassung_fehler
        if titel in self.nicht_zusammenfassbar:
            raise LLMAntwortUngueltigError("refused")
        return "Enterprise IT & Cyber", f"Kurzfassung {titel}"


class Umgebung:
    def __init__(self, db_path) -> None:
        self.db_path = db_path
        self.feeds = Feeds()
        self.llm = LLM()
        self.gesendet: list[str] = []
        self.sendefehler: Exception | None = None
        self.runtime = Runtime(AppConfig("token", "123", "key"), db_path, "fake")
        self.runtime.erstelle_llm = lambda: self.llm
        self.runtime._sende = self._sende

    async def _sende(self, nachricht: str) -> None:
        if self.sendefehler:
            raise self.sendefehler
        self.gesendet.append(nachricht)

    def feed_mit(self, *titel: str) -> None:
        self.feeds.eintraege = [FeedEintrag(f"https://example.com/{t}", t, None) for t in titel]

    def briefing(self, datum: date = MONTAG):
        connection = create_connection(self.db_path)
        try:
            return BriefingRepository(connection).lade(datum)
        finally:
            connection.close()

    def artikel(self, status: ArtikelStatus) -> list[str]:
        connection = create_connection(self.db_path)
        try:
            return [a.titel for a in ArtikelRepository(connection).lies_alle_mit_status(status)]
        finally:
            connection.close()


@pytest.fixture
def umgebung(tmp_path, monkeypatch) -> Umgebung:
    result = Umgebung(tmp_path / "test.db")
    monkeypatch.setattr(module, "FeedparserAdapter", lambda: result.feeds)
    return result


# --- Delivery and Telegram failures ---


class FakeBot:
    """Replaces telegram.Bot and records what would be sent."""

    initialisierungsfehler: Exception | None = None
    sendefehler: Exception | None = None

    def __init__(self) -> None:
        self.gesendet: list[dict] = []

    def __call__(self, token: str) -> "FakeBot":
        assert token == "token"
        return self

    async def __aenter__(self) -> "FakeBot":
        if self.initialisierungsfehler:
            raise self.initialisierungsfehler
        return self

    async def __aexit__(self, *args) -> None:
        pass

    async def send_message(self, **kwargs) -> None:
        self.gesendet.append(kwargs)
        if self.sendefehler:
            raise self.sendefehler


@pytest.fixture
def bot(umgebung, monkeypatch, echte_telegram_pruefung) -> FakeBot:
    fake = FakeBot()
    monkeypatch.setattr(module, "Bot", fake)
    del umgebung.runtime._sende
    return fake


def _text_unter_dem_kopf(nachricht: str) -> str:
    kopf, text = nachricht.split("\n\nℹ️ ")
    assert kopf.startswith("📰 *Dein CIO\\-Briefing*\n")
    return text


def _verursacht(fehler: Exception, ursache: Exception) -> Exception:
    fehler.__cause__ = ursache
    return fehler


def test_message_is_sent_as_markdown_to_the_configured_chat(umgebung, bot) -> None:
    umgebung.feed_mit("A")
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.zustellen(um(7))
    assert len(bot.gesendet) == 1
    assert bot.gesendet[0]["chat_id"] == "123"
    assert bot.gesendet[0]["parse_mode"] == "MarkdownV2"
    assert "*1\\. [A](https://example.com/A)*\n⭐ Relevanz 8/10\n>Kurzfassung A" in bot.gesendet[0]["text"]


@pytest.mark.parametrize("fehler", [
    BadRequest("x"), Forbidden("x"), InvalidToken("x"), RetryAfter(3), ChatMigrated(5),
    _verursacht(NetworkError("x"), httpx.ConnectError("x")),
    _verursacht(TimedOut(), httpx.ConnectTimeout("x")),
    _verursacht(TimedOut(), httpx.PoolTimeout("x")),
], ids=lambda f: type(f.__cause__ or f).__name__)
def test_certain_delivery_failure_is_retried_without_llm_calls(umgebung, bot, fehler) -> None:
    umgebung.feed_mit("A")
    bot.sendefehler = fehler
    umgebung.runtime.zustellen(um(7))
    assert umgebung.briefing()[0] == "bereit"
    aufrufe, abrufe = umgebung.llm.aufrufe, umgebung.feeds.abrufe

    bot.sendefehler = None
    bot.gesendet.clear()
    umgebung.runtime.zustellen(um(7, 5))
    umgebung.runtime.zustellen(um(7, 10))
    assert len(bot.gesendet) == 1
    assert umgebung.briefing()[0] == "versendet"
    assert (umgebung.llm.aufrufe, umgebung.feeds.abrufe) == (aufrufe, abrufe)


@pytest.mark.parametrize("fehler", [TimedOut(), NetworkError("x"), OSError("x")])
def test_failure_before_sending_is_always_certain(umgebung, bot, fehler) -> None:
    umgebung.runtime.vorbereiten(um(4))
    bot.initialisierungsfehler = fehler
    umgebung.runtime.zustellen(um(7))
    assert umgebung.briefing()[0] == "bereit"
    bot.initialisierungsfehler = None
    umgebung.runtime.zustellen(um(7, 5))
    assert len(bot.gesendet) == 1


@pytest.mark.parametrize("fehler", [
    TimedOut(), NetworkError("Bad Gateway"), RuntimeError("x"),
    _verursacht(TimedOut(), httpx.ReadTimeout("x")),
    _verursacht(NetworkError("x"), httpx.ReadError("x")),
])
def test_uncertain_delivery_is_never_repeated(umgebung, bot, fehler) -> None:
    bot.sendefehler = fehler
    umgebung.runtime.zustellen(um(7))
    bot.sendefehler = None
    umgebung.runtime.zustellen(um(7, 5))
    assert len(bot.gesendet) == 1
    assert umgebung.briefing()[0] == "versand_laeuft"


@pytest.mark.parametrize(("methode", "fehler", "status"), [
    ("getMe", httpx.ReadTimeout, "bereit"),
    ("sendMessage", httpx.ConnectError, "bereit"),
    ("sendMessage", httpx.ReadTimeout, "versand_laeuft"),
])
def test_errors_of_the_real_telegram_client_are_classified(
    umgebung, monkeypatch, methode, fehler, status,
) -> None:
    def antworte(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(methode):
            raise fehler("x", request=request)
        return httpx.Response(200, json={
            "ok": True, "result": {"id": 1, "is_bot": True, "first_name": "b", "username": "b"},
        })

    transport = httpx.MockTransport(antworte)
    monkeypatch.setattr(module, "Bot", functools.partial(
        Bot, request=HTTPXRequest(httpx_kwargs={"transport": transport}),
    ))
    del umgebung.runtime._sende
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.zustellen(um(7))
    assert umgebung.briefing()[0] == status


def test_nothing_is_delivered_before_seven_or_on_the_weekend(umgebung) -> None:
    umgebung.runtime.zustellen(um(6, 59))
    umgebung.runtime.zustellen(um(8, tag=date(2026, 11, 29)))
    assert umgebung.gesendet == []
    assert umgebung.briefing() is None


# --- Delivery without a prepared briefing ---


def test_late_start_prepares_and_delivers_the_real_briefing(umgebung) -> None:
    umgebung.feed_mit("A")
    umgebung.runtime.zustellen(um(8))
    assert len(umgebung.gesendet) == 1
    assert "Kurzfassung A" in umgebung.gesendet[0]


def test_without_a_connection_nothing_is_prepared_until_it_is_back(umgebung, bot) -> None:
    umgebung.feed_mit("A")
    umgebung.feeds.ausgefallen = True
    bot.initialisierungsfehler = NetworkError("x")
    umgebung.runtime.zustellen(um(8))
    assert umgebung.briefing() is None
    assert (umgebung.feeds.abrufe, umgebung.llm.aufrufe) == (0, 0)

    umgebung.feeds.ausgefallen = False
    bot.initialisierungsfehler = None
    umgebung.runtime.zustellen(um(8, 5))
    assert len(bot.gesendet) == 1
    assert "Kurzfassung A" in bot.gesendet[0]["text"]


def test_articles_of_a_briefing_that_was_never_delivered_come_the_next_day(
    umgebung, bsi_warnung,
) -> None:
    umgebung.feed_mit("A")
    umgebung.runtime.vorbereiten(um(4))
    dienstag = date(2026, 12, 1)
    umgebung.feed_mit("B")
    umgebung.runtime.vorbereiten(um(4, tag=dienstag))
    umgebung.runtime.zustellen(um(7, tag=dienstag))
    assert umgebung.briefing()[0] == "verfallen"
    assert len(umgebung.gesendet) == 1
    for text in ("Kurzfassung A", "Kurzfassung B", "PHP: Lücke"):
        assert text in umgebung.gesendet[0]


@pytest.mark.parametrize("fehler", [None, TimedOut()])
def test_articles_that_were_or_may_have_been_delivered_never_come_again(umgebung, fehler) -> None:
    umgebung.feed_mit("A")
    umgebung.sendefehler = fehler
    umgebung.runtime.zustellen(um(7))
    umgebung.sendefehler = None
    umgebung.runtime.zustellen(um(7, tag=date(2026, 12, 1)))
    assert "Kurzfassung A" not in umgebung.gesendet[-1]
    assert umgebung.artikel(ArtikelStatus.IM_BRIEFING) == ["A"]


# --- Reports to the external monitor ---


@pytest.fixture
def meldungen(umgebung, monkeypatch) -> list[bool]:
    ergebnis: list[bool] = []
    umgebung.runtime.config = AppConfig(
        "token", "123", "key", alarm_url_briefing="https://monitor.example/x",
    )
    monkeypatch.setattr(
        module, "melde", lambda url, erfolgreich: ergebnis.append((url, erfolgreich)[1]),
    )
    return ergebnis


def test_only_a_delivered_briefing_is_reported(umgebung, meldungen) -> None:
    umgebung.feed_mit("A")
    umgebung.runtime.pflegen(um(6))
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.pflegen(um(6, 50))
    assert meldungen == []
    umgebung.runtime.zustellen(um(7))
    umgebung.runtime.pflegen(um(7, 5))
    umgebung.runtime.pflegen(um(8, tag=date(2026, 11, 29)))
    assert meldungen == [True]


def test_uncertain_delivery_stays_unreported_so_that_the_monitor_raises_the_alarm(
    umgebung, meldungen,
) -> None:
    umgebung.sendefehler = TimedOut()
    umgebung.runtime.zustellen(um(7))
    umgebung.runtime.pflegen(um(7, 5))
    assert meldungen == []


def test_failure_notice_is_reported_as_a_failure(umgebung, meldungen) -> None:
    umgebung.feed_mit("A")
    umgebung.llm.zusammenfassung_fehler = LLMNichtErreichbarError("x")
    umgebung.runtime.zustellen(um(7))
    umgebung.runtime.pflegen(um(7, 5))
    assert meldungen == [False]


def test_failed_backup_does_not_stop_the_report(umgebung, meldungen, monkeypatch) -> None:
    def voll(*args):
        raise OSError("disk full")

    monkeypatch.setattr(module, "sichere_einmal_taeglich", voll)
    umgebung.runtime.zustellen(um(7))
    umgebung.runtime.pflegen(um(7, 5))
    assert meldungen == [True]


def test_delivery_waits_for_a_running_preparation(umgebung, monkeypatch) -> None:
    umgebung.feed_mit("A")
    laeuft, weiter = Event(), Event()
    fasse_zusammen = umgebung.llm.fasse_zusammen

    def langsam(titel, beschreibung):
        laeuft.set()
        assert weiter.wait(5)
        return fasse_zusammen(titel, beschreibung)

    umgebung.llm.fasse_zusammen = langsam
    vorbereitung = Thread(target=umgebung.runtime.vorbereiten, args=(um(6, 45),))
    vorbereitung.start()
    assert laeuft.wait(5)
    zustellung = Thread(target=umgebung.runtime.zustellen, args=(um(7),))
    zustellung.start()
    zustellung.join(0.2)
    assert zustellung.is_alive() and umgebung.gesendet == []
    weiter.set()
    vorbereitung.join(5)
    zustellung.join(5)
    assert len(umgebung.gesendet) == 1
    assert "Kurzfassung A" in umgebung.gesendet[0]
    assert umgebung.llm.aufrufe == 2


def test_hanging_preparation_leads_to_one_failure_notice(umgebung, monkeypatch) -> None:
    monkeypatch.setattr(module, "MAX_WARTEZEIT_SEKUNDEN", 0.05)
    umgebung.feed_mit("A")
    fasse_zusammen = umgebung.llm.fasse_zusammen

    def ueberholt(titel, beschreibung):
        # The delivery gives up waiting while this summary is still running.
        zustellung = Thread(target=umgebung.runtime.zustellen, args=(um(7),))
        zustellung.start()
        zustellung.join(5)
        return fasse_zusammen(titel, beschreibung)

    umgebung.llm.fasse_zusammen = ueberholt
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7, 30))
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet] == [FEHLERNACHRICHT]
    assert umgebung.artikel(ArtikelStatus.BEWERTET) == ["A"]


def test_overlapping_deliveries_do_not_overtake_each_other(umgebung) -> None:
    umgebung.feed_mit("A")
    fasse_zusammen = umgebung.llm.fasse_zusammen

    def mit_zweiter_zustellung(titel, beschreibung):
        umgebung.runtime.zustellen(um(8, 5))
        return fasse_zusammen(titel, beschreibung)

    umgebung.llm.fasse_zusammen = mit_zweiter_zustellung
    umgebung.runtime.zustellen(um(8))
    assert len(umgebung.gesendet) == 1
    assert "Kurzfassung A" in umgebung.gesendet[0]


def test_failed_preparation_sends_one_failure_notice_without_repeated_llm_cost(umgebung) -> None:
    umgebung.feed_mit("A")
    umgebung.llm.zusammenfassung_fehler = LLMNichtErreichbarError("x")
    umgebung.runtime.zustellen(um(7))
    aufrufe = umgebung.llm.aufrufe
    umgebung.runtime.zustellen(um(7, 5))
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet] == [FEHLERNACHRICHT]
    assert umgebung.llm.aufrufe == aufrufe
    assert umgebung.artikel(ArtikelStatus.BEWERTET) == ["A"]


# --- Feed outages ---


def test_feeds_that_recover_before_the_second_run_give_a_real_briefing(umgebung) -> None:
    umgebung.feed_mit("A")
    umgebung.feeds.ausgefallen = True
    umgebung.runtime.vorbereiten(um(4))
    assert umgebung.briefing() is None
    assert umgebung.llm.aufrufe == 0
    umgebung.feeds.ausgefallen = False
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "Kurzfassung A" in umgebung.gesendet[0]
    assert "nicht erreichbar" not in umgebung.gesendet[0]


def test_stored_articles_are_used_when_all_feeds_stay_down(umgebung) -> None:
    umgebung.feed_mit("A", "B")
    umgebung.runtime.vorbereiten(um(4, tag=date(2026, 11, 29)))
    umgebung.feeds.ausgefallen = True
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "Kurzfassung A" in umgebung.gesendet[0]
    assert "Kurzfassung B" in umgebung.gesendet[0]
    assert "Alle Nachrichtenquellen waren nicht erreichbar" in umgebung.gesendet[0]
    assert "Kein relevantes Briefing" not in umgebung.gesendet[0]


def test_outage_without_stored_articles_gives_the_explicit_empty_message(umgebung) -> None:
    umgebung.feeds.ausgefallen = True
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    umgebung.runtime.zustellen(um(7, 5))
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet] == [
        "Kein relevantes Briefing heute\\. Hinweis: Alle Nachrichtenquellen waren nicht erreichbar\\."
    ]


def test_outage_message_survives_failing_scoring_of_stored_articles(umgebung) -> None:
    umgebung.feed_mit("A")
    umgebung.runtime.feeds_abrufen()
    umgebung.feeds.ausgefallen = True
    umgebung.llm.scores["A"] = LLMNichtErreichbarError("x")
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert _text_unter_dem_kopf(umgebung.gesendet[0]).startswith("Kein relevantes Briefing heute\\.")
    assert "1 Artikel konnte nicht bewertet werden" in umgebung.gesendet[0]


# --- LLM outages ---


def test_llm_outage_during_early_scoring_is_repaired_by_the_second_run(umgebung) -> None:
    umgebung.feed_mit("Belanglos", *(f"Kritisch{i}" for i in range(20)))
    umgebung.llm.scores["Belanglos"] = 2
    umgebung.llm.ausfall_bei_aufruf = range(2, 7)
    umgebung.runtime.vorbereiten(um(4))
    assert umgebung.llm.aufrufe == 6
    assert umgebung.briefing() is None
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert umgebung.gesendet[0].count("Kurzfassung Kritisch") == 5
    assert "nicht bewertet" not in umgebung.gesendet[0]


@pytest.mark.parametrize("anzahl", [3, 10])
def test_llm_outage_during_early_synthesis_is_repaired_by_the_second_run(umgebung, anzahl) -> None:
    umgebung.feed_mit(*(f"T{i}" for i in range(anzahl)))
    # The first summary succeeds, the following ones do not.
    umgebung.llm.ausfall_bei_aufruf = range(anzahl + 2, anzahl + 7)
    umgebung.runtime.vorbereiten(um(4))
    assert umgebung.briefing() is None
    umgebung.llm.ausfall_bei_aufruf = range(0)
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert umgebung.gesendet[0].count("Kurzfassung") == min(anzahl, 5)
    assert "fehlt eine Zusammenfassung" not in umgebung.gesendet[0]


@pytest.mark.parametrize("feeds_ausgefallen", [False, True])
def test_lasting_llm_outage_is_not_reported_as_nothing_relevant(umgebung, feeds_ausgefallen) -> None:
    umgebung.feed_mit("A", "B", "C", *(f"T{i}" for i in range(10)))
    umgebung.llm.scores = {t: 2 for t in "ABC"}
    umgebung.runtime.feeds_abrufen()
    umgebung.feeds.ausgefallen = feeds_ausgefallen
    umgebung.llm.ausfall_bei_aufruf = range(4, 1000)
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.vorbereiten(um(6, 45))
    assert umgebung.briefing() is None
    umgebung.runtime.zustellen(um(7))
    aufrufe = umgebung.llm.aufrufe
    umgebung.runtime.zustellen(um(7, 5))
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet] == [FEHLERNACHRICHT]
    assert umgebung.llm.aufrufe == aufrufe


def test_last_attempt_keeps_the_partial_result_of_an_llm_outage(umgebung) -> None:
    umgebung.feed_mit(*(f"T{i}" for i in range(10)))
    # Scoring works for two articles, stops after five failures; summaries work again.
    umgebung.llm.ausfall_bei_aufruf = range(3, 8)
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert umgebung.gesendet[0].count("Kurzfassung") == 2
    assert "8 Artikel konnten nicht bewertet werden" in umgebung.gesendet[0]


# --- Scoring results ---


def test_nothing_relevant_gives_the_explicit_empty_message(umgebung) -> None:
    umgebung.feed_mit("A")
    umgebung.llm.scores["A"] = 2
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.zustellen(um(7))
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet] == [
        "Kein relevantes Briefing heute\\. Die verfügbaren Nachrichtenquellen wurden geprüft\\."
    ]


def test_one_unscorable_article_among_irrelevant_ones_is_no_failure(umgebung) -> None:
    umgebung.feed_mit("A", "B", "C", "D", "E")
    umgebung.llm.scores = {t: 2 for t in "ABCD"} | {"E": LLMAntwortUngueltigError("x")}
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert _text_unter_dem_kopf(umgebung.gesendet[0]).startswith("Kein relevantes Briefing heute\\.")
    assert "1 Artikel konnte nicht bewertet werden" in umgebung.gesendet[0]


def test_failed_scoring_of_every_article_sends_the_failure_notice(umgebung) -> None:
    umgebung.feed_mit("A", "B")
    umgebung.llm.scores = {t: LLMNichtErreichbarError("x") for t in "AB"}
    with pytest.raises(RuntimeError, match="Scoring"):
        umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.zustellen(um(7))
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet] == [FEHLERNACHRICHT]


def test_newest_articles_of_one_run_win_with_equal_scores(umgebung) -> None:
    jetzt = datetime.now(timezone.utc)
    umgebung.feeds.eintraege = [
        FeedEintrag(f"https://example.com/{i}", f"T{i}", jetzt - timedelta(hours=10 * i))
        for i in range(7)
    ]
    umgebung.runtime.vorbereiten(um(4))
    assert [e.artikel.titel for e in umgebung.briefing()[2]] == ["T0", "T1", "T2", "T3", "T4"]


# --- Ingestion between the briefings ---


def test_weekend_preparation_only_reads_the_feeds(umgebung) -> None:
    sonntag = date(2026, 11, 29)
    umgebung.feed_mit("A")
    umgebung.runtime.vorbereiten(um(4, tag=sonntag))
    assert umgebung.briefing(sonntag) is None
    assert umgebung.artikel(ArtikelStatus.EINGEGANGEN) == ["A"]
    assert umgebung.llm.aufrufe == 0


def test_feed_run_stores_articles_without_llm_or_briefing(umgebung) -> None:
    umgebung.feed_mit("A")
    umgebung.runtime.erstelle_llm = lambda: pytest.fail("LLM must not be used")
    umgebung.runtime.feeds_abrufen()
    assert umgebung.artikel(ArtikelStatus.EINGEGANGEN) == ["A"]
    assert umgebung.briefing(datetime.now(BERLIN).date()) is None


def test_feed_run_is_skipped_while_a_preparation_is_running(umgebung) -> None:
    with umgebung.runtime._vorbereitung_lock:
        umgebung.runtime.feeds_abrufen()
    assert umgebung.feeds.abrufe == 0


class Uhr(datetime):
    """Replaces the datetime class, so that ingestion and delivery see the simulated time."""

    jetzt = um(0)

    @classmethod
    def now(cls, tz=None) -> datetime:
        return cls.jetzt.astimezone(tz)


@pytest.fixture
def simuliere_tag(umgebung, monkeypatch):
    """Run the preparation and the delivery of one day at their simulated times."""
    monkeypatch.setattr(module, "datetime", Uhr)
    monkeypatch.setattr(ingestion_module, "datetime", Uhr)

    def simuliere(tag: int) -> None:
        datum = MONTAG + timedelta(days=tag)
        for lauf, stunde in ((umgebung.runtime.vorbereiten, 4), (umgebung.runtime.zustellen, 7)):
            monkeypatch.setattr(Uhr, "jetzt", um(stunde, tag=datum))
            lauf(Uhr.jetzt)

    return simuliere


def test_article_without_a_usable_summary_is_named_only_once(umgebung, simuliere_tag) -> None:
    umgebung.llm.nicht_zusammenfassbar = {"Abgelehnt"}
    umgebung.feed_mit("Abgelehnt", "Gut")
    for tag in range(3):
        simuliere_tag(tag)
    assert ["example\\.com/Abgelehnt" in n for n in umgebung.gesendet] == [True, False, False]
    assert "Kurzfassung Gut" in umgebung.gesendet[0]
    leer = "Kein relevantes Briefing heute\\. Die verfügbaren Nachrichtenquellen wurden geprüft\\."
    assert [_text_unter_dem_kopf(n) for n in umgebung.gesendet[1:]] == [leer, leer]


def test_named_article_is_not_sent_again_when_its_summary_works_later(umgebung, simuliere_tag) -> None:
    umgebung.llm.nicht_zusammenfassbar = {"Abgelehnt"}
    umgebung.feed_mit("Abgelehnt")
    simuliere_tag(0)
    umgebung.llm.nicht_zusammenfassbar = set()
    simuliere_tag(1)
    assert ["Abgelehnt" in n for n in umgebung.gesendet] == [True, False]


def test_article_that_stays_in_the_feed_is_delivered_only_once(umgebung, simuliere_tag) -> None:
    umgebung.feed_mit("Dauergast")
    for tag in range(5):
        simuliere_tag(tag)
    assert len(umgebung.gesendet) == 5
    assert ["Dauergast" in nachricht for nachricht in umgebung.gesendet] == [True] + [False] * 4


# --- Critical BSI warnings ---


@pytest.fixture
def bsi_warnung(umgebung, monkeypatch) -> str:
    titel = "[NEU] [kritisch] PHP: Lücke"
    lies = umgebung.feeds.lies_eintraege

    def lies_eintraege(feed_url: str) -> list[FeedEintrag]:
        eintraege = lies(feed_url)
        if feed_url == module.QUELLEN_FEED_URLS[Quelle.BSI]:
            return [FeedEintrag("https://bsi.example/1", titel, None)]
        return eintraege

    monkeypatch.setattr(umgebung.feeds, "lies_eintraege", lies_eintraege)
    return titel


def test_critical_warning_is_delivered_despite_a_lasting_llm_outage(umgebung, bsi_warnung) -> None:
    umgebung.feed_mit(*"ABCDEFG")
    umgebung.llm.ausfall_bei_aufruf = range(1, 1000)
    umgebung.runtime.vorbereiten(um(4))
    assert umgebung.briefing() is None
    umgebung.runtime.zustellen(um(7))
    umgebung.runtime.zustellen(um(7, 5))
    assert len(umgebung.gesendet) == 1
    assert "PHP: Lücke](https://bsi.example/1)" in umgebung.gesendet[0]
    assert "Die Nachrichten konnten heute nicht vollständig ausgewertet werden\\." in umgebung.gesendet[0]
    assert "7 Artikel konnten nicht bewertet werden" in umgebung.gesendet[0]
    assert "relevant" not in umgebung.gesendet[0]


def test_critical_warning_is_delivered_if_no_summary_is_possible(umgebung, bsi_warnung) -> None:
    umgebung.feed_mit("A")
    umgebung.llm.zusammenfassung_fehler = LLMNichtErreichbarError("down")
    umgebung.runtime.vorbereiten(um(4))
    assert umgebung.briefing() is None
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "PHP: Lücke" in umgebung.gesendet[0]
    assert "fehlt eine Zusammenfassung" in umgebung.gesendet[0]


def test_critical_warning_and_news_are_delivered_once(umgebung, bsi_warnung) -> None:
    umgebung.feed_mit("A")
    for tag in (MONTAG, MONTAG + timedelta(days=1)):
        umgebung.runtime.vorbereiten(um(4, tag=tag))
        umgebung.runtime.zustellen(um(7, tag=tag))
    assert ["PHP" in n for n in umgebung.gesendet] == [True, False]
    assert "[A](https://example.com/A)" in umgebung.gesendet[0]


@pytest.mark.parametrize(("fehler", "anzahl"), [
    (LLMNichtErreichbarError("x"), 1), (LLMNichtErreichbarError("x"), 4),
    (LLMAntwortUngueltigError("x"), 7),
])
def test_unscored_news_are_never_called_irrelevant(umgebung, bsi_warnung, fehler, anzahl) -> None:
    titel = "ABCDEFG"[:anzahl]
    umgebung.feed_mit(*titel)
    umgebung.runtime.feeds_abrufen()
    umgebung.feeds.ausgefallen = True
    umgebung.runtime.feeds_abrufen()
    umgebung.llm.scores = {t: fehler for t in titel}
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "PHP: Lücke" in umgebung.gesendet[0]
    assert "Die Nachrichten konnten heute nicht vollständig ausgewertet werden\\." in umgebung.gesendet[0]
    assert "relevant" not in umgebung.gesendet[0]


def test_partly_scored_news_are_described_as_such(umgebung, bsi_warnung) -> None:
    umgebung.feed_mit(*"ABCD")
    umgebung.llm.scores = {"A": 2} | {t: LLMAntwortUngueltigError("x") for t in "BCD"}
    umgebung.runtime.vorbereiten(um(4))
    umgebung.runtime.zustellen(um(7))
    assert "Die Nachrichten konnten heute nicht vollständig ausgewertet werden\\." in umgebung.gesendet[0]
    assert "3 Artikel konnten nicht bewertet werden" in umgebung.gesendet[0]
    assert "relevant" not in umgebung.gesendet[0]


def test_warnings_alone_do_not_end_the_retries_for_the_news(umgebung, bsi_warnung) -> None:
    umgebung.feed_mit(*"ABC")
    umgebung.llm.ausfall_bei_aufruf = range(1, 4)
    with pytest.raises(RuntimeError, match="Scoring"):
        umgebung.runtime.vorbereiten(um(4))
    assert umgebung.briefing() is None
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "PHP: Lücke" in umgebung.gesendet[0]
    assert umgebung.gesendet[0].count("Kurzfassung") == 3


def test_minor_bsi_advisories_do_not_hide_that_no_news_could_be_scored(umgebung, monkeypatch) -> None:
    monkeypatch.setattr(umgebung.feeds, "lies_eintraege", lambda feed_url: {
        module.QUELLEN_FEED_URLS[Quelle.BSI]: [
            FeedEintrag("https://bsi.example/1", "[NEU] [mittel] Editor: Lücke", None),
        ],
        module.QUELLEN_FEED_URLS[Quelle.CIO_COM]: [FeedEintrag("https://example.com/A", "A", None)],
    }.get(feed_url, []))
    umgebung.llm.ausfall_bei_aufruf = range(1, 2)
    with pytest.raises(RuntimeError, match="Scoring"):
        umgebung.runtime.vorbereiten(um(4))
    assert umgebung.briefing() is None
    umgebung.runtime.vorbereiten(um(6, 45))
    umgebung.runtime.zustellen(um(7))
    assert len(umgebung.gesendet) == 1
    assert "Kurzfassung A" in umgebung.gesendet[0]
    assert "Editor" not in umgebung.gesendet[0]
