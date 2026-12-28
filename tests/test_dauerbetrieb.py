"""Permanent operation: monitoring, backups, single instances, log files, status."""

import asyncio
import json
import logging
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from threading import Event, Thread
from time import sleep

import httpx
import pytest
from telegram.error import NetworkError

import cio_info_agent.__main__ as main
from cio_info_agent.infrastructure import lebenszeichen, logging_config
from cio_info_agent.infrastructure.betriebsstatus import ermittle_status
from cio_info_agent.infrastructure.config import AppConfig, MissingConfigError
from cio_info_agent.infrastructure.logging_config import configure_logging
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.persistence.sicherung import (
    MAX_SICHERUNGEN, kopiere_datenbank, sichere_einmal_taeglich, vorhandene_sicherungen,
)
from cio_info_agent.infrastructure.prozess_sperre import (
    ProzessLaeuftBereitsError, ProzessSperre, laeuft,
)
from cio_info_agent.infrastructure.runtime import BERLIN, FEHLERNACHRICHT, Runtime

MONTAG = date(2026, 11, 30)
URL = "https://monitor.example/geheim"


# --- Signs of life ---


@pytest.fixture
def aufrufe(monkeypatch) -> list[str]:
    ergebnis: list[str] = []

    def get(url, timeout):
        ergebnis.append(url)
        return httpx.Response(200, request=httpx.Request("GET", url))

    monkeypatch.setattr(lebenszeichen.httpx, "get", get)
    return ergebnis


def test_success_and_failure_use_different_addresses(aufrufe) -> None:
    assert lebenszeichen.melde(URL)
    assert lebenszeichen.melde(URL, erfolgreich=False)
    assert aufrufe == [URL, f"{URL}/fail"]


def test_without_an_address_nothing_is_called(aufrufe) -> None:
    assert not lebenszeichen.melde("")
    assert aufrufe == []


@pytest.mark.parametrize("antwort", [
    httpx.ConnectError(URL), httpx.Response(404), httpx.Response(200, text="OK (not found)"),
])
def test_monitor_outage_is_logged_without_the_secret_address(monkeypatch, caplog, antwort) -> None:
    def get(url, timeout):
        if isinstance(antwort, Exception):
            raise antwort
        antwort.request = httpx.Request("GET", url)
        return antwort

    monkeypatch.setattr(lebenszeichen.httpx, "get", get)
    assert not lebenszeichen.melde(URL)
    assert "Sign of life was not accepted" in caplog.text
    assert "geheim" not in caplog.text


def test_bot_reports_only_while_telegram_answers(monkeypatch) -> None:
    gemeldet = []
    monkeypatch.setattr(main, "melde", gemeldet.append)
    monkeypatch.setattr(main, "LEBENSZEICHEN_SEKUNDEN", 0)

    class Bot:
        aufrufe = 0

        async def get_me(self):
            self.aufrufe += 1
            if self.aufrufe == 1:
                raise NetworkError("x")
            if self.aufrufe == 3:
                raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.melde_regelmaessig(Bot(), URL))
    assert gemeldet == [URL]


def test_monitor_addresses_are_optional_but_must_be_encrypted(monkeypatch) -> None:
    for name, wert in (
        ("TELEGRAM_BOT_TOKEN", "t"), ("TELEGRAM_CHAT_ID", "1"), ("ANTHROPIC_API_KEY", "k"),
        ("LLM_PROVIDER", ""), ("HEALTHCHECK_BRIEFING_URL", ""), ("HEALTHCHECK_BOT_URL", f"{URL}/"),
    ):
        monkeypatch.setenv(name, wert)
    config = AppConfig.from_env()
    assert (config.alarm_url_briefing, config.alarm_url_bot) == ("", URL)
    assert "geheim" not in repr(config)
    monkeypatch.setenv("HEALTHCHECK_BOT_URL", "http://monitor.example/geheim")
    with pytest.raises(ValueError, match="HEALTHCHECK_BOT_URL") as fehler:
        AppConfig.from_env()
    assert "geheim" not in str(fehler.value)


# --- Backups ---


def _datenbank_mit_briefing(pfad, text: str = "Text") -> None:
    connection = create_connection(pfad)
    BriefingRepository(connection).erstelle(MONTAG, [], (), text)
    connection.close()


def test_backup_contains_changes_of_a_database_in_use_and_can_be_restored(tmp_path) -> None:
    db, kopie, neu = tmp_path / "live.db", tmp_path / "b" / "kopie.db", tmp_path / "neu.db"
    offen = create_connection(db)
    BriefingRepository(offen).erstelle(MONTAG, [], (), "Nur im WAL")
    assert (tmp_path / "live.db-wal").stat().st_size > 0
    kopiere_datenbank(db, kopie)
    offen.close()
    assert [p.name for p in kopie.parent.iterdir()] == ["kopie.db"]

    neu.write_bytes(kopie.read_bytes())
    with closing(create_connection(neu)) as connection:
        assert BriefingRepository(connection).lade(MONTAG)[1] == "Nur im WAL"


def test_one_backup_per_day_and_only_the_latest_are_kept(tmp_path) -> None:
    db, ordner = tmp_path / "live.db", tmp_path / "sicherungen"
    assert not sichere_einmal_taeglich(db, ordner, MONTAG)
    _datenbank_mit_briefing(db)
    ordner.mkdir()
    fremd = ordner / "cionews-wichtig.db"
    fremd.write_text("x")
    for tag in range(MAX_SICHERUNGEN + 3):
        assert sichere_einmal_taeglich(db, ordner, MONTAG + timedelta(days=tag))
        assert not sichere_einmal_taeglich(db, ordner, MONTAG + timedelta(days=tag))
    namen = [p.stem for p in vorhandene_sicherungen(ordner)]
    assert len(namen) == MAX_SICHERUNGEN
    assert namen[0] == "cionews-2026-12-03" and namen[-1] == "cionews-2026-12-16"
    assert fremd.exists()


def test_damaged_database_never_replaces_a_backup(tmp_path) -> None:
    db, ordner = tmp_path / "live.db", tmp_path / "sicherungen"
    _datenbank_mit_briefing(db)
    assert sichere_einmal_taeglich(db, ordner, MONTAG)
    db.write_bytes(b"defekt" * 1000)
    with pytest.raises(sqlite3.DatabaseError):
        sichere_einmal_taeglich(db, ordner, MONTAG + timedelta(days=1))
    assert [p.name for p in ordner.iterdir()] == ["cionews-2026-11-30.db"]
    with pytest.raises(FileNotFoundError):
        kopiere_datenbank(tmp_path / "fehlt.db", tmp_path / "neu.db")
    assert not (tmp_path / "fehlt.db").exists()


# --- Single instance ---


def test_lock_is_held_by_one_process_and_ends_with_it(tmp_path) -> None:
    db = tmp_path / "live.db"
    code = (
        "import sys\n"
        "from cio_info_agent.infrastructure.prozess_sperre import ProzessSperre\n"
        "with ProzessSperre(sys.argv[1], 'bot'):\n"
        "    print('bereit', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    prozess = subprocess.Popen(
        [sys.executable, "-c", code, str(db)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        assert prozess.stdout.readline().strip() == b"bereit"
        assert laeuft(db, "bot")
        assert not laeuft(db, "scheduler")
        with pytest.raises(ProzessLaeuftBereitsError):
            ProzessSperre(db, "bot").__enter__()
    finally:
        prozess.kill()
        prozess.communicate(timeout=10)
    assert not laeuft(db, "bot")


def test_start_survives_a_simultaneous_status_query(tmp_path) -> None:
    db = tmp_path / "live.db"
    gesperrt = Event()

    def frage_ab() -> None:
        with ProzessSperre(db, "bot"):
            gesperrt.set()
            sleep(0.2)

    abfrage = Thread(target=frage_ab)
    abfrage.start()
    assert gesperrt.wait(5)
    with ProzessSperre(db, "bot", wartezeit=5):
        assert laeuft(db, "bot")
    abfrage.join()


# --- Start and log file ---


@pytest.fixture
def root_logger():
    root = logging.getLogger()
    handler, level = list(root.handlers), root.level
    yield root
    for eigener in root.handlers:
        if eigener not in handler:
            eigener.close()
    root.handlers[:] = handler
    root.setLevel(level)


def test_log_file_is_written_without_a_console_and_limited_in_size(
    tmp_path, monkeypatch, root_logger,
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(logging_config, "_MAX_BYTES_JE_DATEI", 500)
    configure_logging(tmp_path / "logs" / "bot.log")
    for i in range(100):
        logging.getLogger("test").info("Zeile %d", i)
    dateien = sorted(p.name for p in (tmp_path / "logs").iterdir())
    assert dateien == ["bot.log", *(f"bot.log.{i}" for i in range(1, 6))]
    letzte = (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8").splitlines()[-1]
    assert json.loads(letzte)["message"] == "Zeile 99"


@pytest.mark.parametrize(("fehler", "erwartet"), [
    (MissingConfigError("TELEGRAM_BOT_TOKEN"), "not set: TELEGRAM_BOT_TOKEN"),
    (RuntimeError("x"), "The process bot ended with an error"),
])
def test_failed_start_leaves_a_trace_in_the_log_file(
    tmp_path, monkeypatch, root_logger, fehler, erwartet,
) -> None:
    def scheitere():
        raise fehler

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["cio", "bot", "--log-dir", "logs"])
    monkeypatch.setattr(main, "runtime_aus_umgebung", scheitere)
    with pytest.raises(type(fehler)):
        main.main()
    assert erwartet in (tmp_path / "logs" / "bot.log").read_text(encoding="utf-8")


def test_second_instance_ends_without_starting(tmp_path, monkeypatch, root_logger) -> None:
    runtime = Runtime(AppConfig("token", "123", "key"), tmp_path / "live.db", "fake")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["cio", "scheduler"])
    monkeypatch.setattr(main, "runtime_aus_umgebung", lambda: runtime)
    monkeypatch.setattr(main, "SPERRE_WARTEZEIT_SEKUNDEN", 0)
    gestartet = []
    monkeypatch.setattr(runtime, "scheduler_starten", lambda: gestartet.append(1))
    with ProzessSperre(runtime.db_path, "scheduler"):
        with pytest.raises(SystemExit) as ende:
            main.main()
    assert ende.value.code == 1 and gestartet == []
    main.main()
    assert gestartet == [1]


# --- Status ---


def test_status_names_every_problem(tmp_path) -> None:
    runtime = Runtime(AppConfig("token", "123", "key"), tmp_path / "live.db", "fake")
    in_ordnung, text = ermittle_status(runtime, datetime(2026, 11, 30, 8, tzinfo=BERLIN))
    assert not in_ordnung
    assert text.splitlines() == [
        "[!!] Scheduler: läuft nicht",
        "[!!] Bot: läuft nicht",
        "[!!] Briefing 30.11.2026: fehlt",
        "[!!] Letzte Sicherung: keine",
        "[!!] Alarm Briefing: nicht eingerichtet",
        "[!!] Alarm Bot: nicht eingerichtet",
    ]
    assert "[OK] Briefing 30.11.2026: noch nicht fällig" in ermittle_status(
        runtime, datetime(2026, 11, 30, 6, tzinfo=BERLIN),
    )[1]


def test_status_reports_a_failure_notice_and_outdated_backups(tmp_path) -> None:
    runtime = Runtime(AppConfig("token", "123", "key"), tmp_path / "live.db", "fake")
    connection = create_connection(runtime.db_path)
    repo = BriefingRepository(connection)
    repo.erstelle(MONTAG, [], (), FEHLERNACHRICHT)
    repo.beanspruche(MONTAG)
    jetzt = datetime(2026, 11, 30, 8, tzinfo=BERLIN)
    repo.versendet(MONTAG, jetzt)
    connection.close()
    runtime.pflegen(jetzt - timedelta(days=4))
    text = ermittle_status(runtime, jetzt)[1]
    assert "[!!] Briefing 30.11.2026: nicht erstellt, nur die Fehlernachricht" in text
    assert "[!!] Letzte Sicherung: 2026-11-26" in text


def test_status_is_good_if_everything_works(tmp_path) -> None:
    config = AppConfig("token", "123", "key", alarm_url_briefing=URL, alarm_url_bot=URL)
    runtime = Runtime(config, tmp_path / "live.db", "fake")
    connection = create_connection(runtime.db_path)
    repo = BriefingRepository(connection)
    repo.erstelle(MONTAG, [], (), "Text")
    repo.beanspruche(MONTAG)
    jetzt = datetime(2026, 11, 30, 8, tzinfo=BERLIN)
    repo.versendet(MONTAG, jetzt)
    connection.close()
    runtime.pflegen(jetzt - timedelta(days=1))
    with ProzessSperre(runtime.db_path, "scheduler"), ProzessSperre(runtime.db_path, "bot"):
        in_ordnung, text = ermittle_status(runtime, jetzt)
    assert in_ordnung, text
    assert "[OK] Letzte Sicherung: 2026-11-29" in text
    assert "geheim" not in text
