"""Verify schedule registration and Berlin summer/winter delivery times."""

from datetime import datetime
from threading import Event, Thread

import pytest
from apscheduler.triggers.cron import CronTrigger

from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime


class FakeScheduler:
    """Records job registrations instead of running them."""

    erstellt: list["FakeScheduler"] = []

    def __init__(self, timezone):
        self.timezone = timezone
        self.jobs = {}
        self.started = False
        self.erstellt.append(self)

    def add_job(self, func, trigger, **kwargs):
        self.jobs[kwargs.pop("id")] = (func.__name__, trigger, kwargs)

    def start(self):
        self.started = True


def _starte_scheduler(monkeypatch, tmp_path, jetzt: datetime) -> FakeScheduler:
    import cio_info_agent.infrastructure.runtime as module

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return jetzt.replace(tzinfo=tz)

    monkeypatch.setattr(FakeScheduler, "erstellt", [])
    monkeypatch.setattr(module, "datetime", FixedDatetime)
    monkeypatch.setattr(module, "BlockingScheduler", FakeScheduler)
    Runtime(AppConfig("token", "123", "key"), tmp_path / "test.db", "fake").scheduler_starten()
    return FakeScheduler.erstellt[0]


def test_scheduler_registers_every_job_with_function_and_time(monkeypatch, tmp_path) -> None:
    scheduler = _starte_scheduler(monkeypatch, tmp_path, datetime(2026, 11, 29, 12))
    assert scheduler.timezone == BERLIN
    assert scheduler.started
    zeiten = {
        job_id: (func, trigger, kw.get("day_of_week"), kw.get("hour"), kw["minute"])
        for job_id, (func, trigger, kw) in scheduler.jobs.items()
    }
    assert zeiten == {
        "ingestion": ("vorbereiten", "cron", None, 4, 0),
        "ingestion_retry": ("vorbereiten", "cron", "mon-fri", 6, 45),
        "feed_abruf": ("feeds_abrufen", "cron", None, "1-23/2", 30),
        "zustellung": ("zustellen", "cron", "mon-fri", "7-23", "*/5"),
        "pflege": ("pflegen", "cron", None, None, "*/5"),
    }
    for _, _, kwargs in scheduler.jobs.values():
        assert kwargs["misfire_grace_time"] >= 3600
        assert kwargs["coalesce"] is True
        assert kwargs["max_instances"] == 1


def _ausfuehrungen(trigger: CronTrigger, tag: datetime) -> list[tuple[int, int]]:
    zeiten, naechste = [], trigger.get_next_fire_time(None, tag)
    while naechste is not None and naechste.date() == tag.date():
        zeiten.append((naechste.hour, naechste.minute))
        naechste = trigger.get_next_fire_time(naechste, naechste)
    return zeiten


def test_registered_jobs_fire_at_the_expected_times_of_a_weekday(monkeypatch, tmp_path) -> None:
    scheduler = _starte_scheduler(monkeypatch, tmp_path, datetime(2026, 11, 29, 12))
    montag = datetime(2026, 11, 30, tzinfo=BERLIN)

    def trigger(job_id: str) -> CronTrigger:
        kwargs = scheduler.jobs[job_id][2]
        felder = {k: kwargs[k] for k in ("day_of_week", "hour", "minute") if k in kwargs}
        return CronTrigger(timezone=BERLIN, **felder)

    assert _ausfuehrungen(trigger("feed_abruf"), montag) == [(h, 30) for h in range(1, 24, 2)]
    zustellungen = _ausfuehrungen(trigger("zustellung"), montag)
    assert zustellungen[:3] == [(7, 0), (7, 5), (7, 10)]
    assert zustellungen[-1] == (23, 55)
    assert _ausfuehrungen(trigger("zustellung"), datetime(2026, 11, 29, tzinfo=BERLIN)) == []


def test_weekday_seven_oclock_stays_local_across_daylight_saving() -> None:
    trigger = CronTrigger(day_of_week="mon-fri", hour=7, minute=0, timezone=BERLIN)
    for now in (
        datetime(2026, 3, 29, 12, tzinfo=BERLIN),
        datetime(2026, 10, 25, 12, tzinfo=BERLIN),
    ):
        delivery = trigger.get_next_fire_time(None, now)
        assert delivery.weekday() == 0
        assert (delivery.hour, delivery.minute) == (7, 0)


@pytest.mark.parametrize(("stunde", "job"), [
    (3, None),
    (5, ("startup_preparation", "vorbereiten")),
    (8, ("startup_delivery", "zustellen")),
])
def test_weekday_start_catches_up_what_is_due(monkeypatch, tmp_path, stunde, job) -> None:
    scheduler = _starte_scheduler(monkeypatch, tmp_path, datetime(2026, 11, 30, stunde))
    startup = {i: j for i, j in scheduler.jobs.items() if j[1] == "date"}
    assert [(i, j[0]) for i, j in startup.items()] == ([job] if job else [])
    for _, _, kwargs in startup.values():
        assert kwargs["run_date"].hour == stunde


def test_overlapping_preparations_do_not_run_concurrently(monkeypatch, tmp_path) -> None:
    runtime = Runtime(AppConfig("token", "123", "key"), tmp_path / "test.db", "fake")
    started = Event()
    release = Event()
    calls = []

    def prepare(now):
        calls.append(now)
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(runtime, "_vorbereiten", prepare)
    thread = Thread(target=runtime.vorbereiten)
    thread.start()
    try:
        assert started.wait(5)
        runtime.vorbereiten()
        assert len(calls) == 1
    finally:
        release.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
