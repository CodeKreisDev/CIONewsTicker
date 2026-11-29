"""Verify schedule registration and Berlin summer/winter delivery times."""

from datetime import datetime
from threading import Event, Thread

from apscheduler.triggers.cron import CronTrigger

from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime


def test_scheduler_registers_daily_ingestion_and_weekday_delivery(monkeypatch, tmp_path) -> None:
    import cio_info_agent.infrastructure.runtime as module

    class Sunday(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 29, 12, 0, tzinfo=tz)

    class FakeScheduler:
        def __init__(self, timezone):
            self.timezone = timezone
            self.jobs = []
            captured.append(self)

        def add_job(self, func, trigger, **kwargs):
            self.jobs.append((func.__name__, trigger, kwargs))

        def start(self):
            self.started = True

    captured = []
    monkeypatch.setattr(module, "datetime", Sunday)
    monkeypatch.setattr(module, "BlockingScheduler", FakeScheduler)
    Runtime(AppConfig("token", "123", "key"), tmp_path / "test.db", "fake").scheduler_starten()
    scheduler = captured[0]
    jobs = {job[2]["id"]: job[2] for job in scheduler.jobs}
    assert scheduler.timezone == BERLIN
    assert scheduler.started
    assert (jobs["ingestion"]["hour"], jobs["ingestion"]["minute"]) == (4, 0)
    assert (jobs["zustellung"]["day_of_week"], jobs["zustellung"]["hour"],
            jobs["zustellung"]["minute"]) == ("mon-fri", 7, 0)


def test_weekday_seven_oclock_stays_local_across_daylight_saving() -> None:
    trigger = CronTrigger(day_of_week="mon-fri", hour=7, minute=0, timezone=BERLIN)
    for now in (
        datetime(2026, 3, 29, 12, tzinfo=BERLIN),
        datetime(2026, 10, 25, 12, tzinfo=BERLIN),
    ):
        delivery = trigger.get_next_fire_time(None, now)
        assert delivery.weekday() == 0
        assert (delivery.hour, delivery.minute) == (7, 0)


def test_restart_after_delivery_time_schedules_immediate_delivery_not_preparation(
    monkeypatch, tmp_path,
) -> None:
    import cio_info_agent.infrastructure.runtime as module

    class Monday(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 30, 8, 0, tzinfo=tz)

    class FakeScheduler:
        def __init__(self, timezone):
            self.jobs = []
            captured.append(self)

        def add_job(self, func, trigger, **kwargs):
            self.jobs.append((func.__name__, trigger, kwargs))

        def start(self):
            pass

    captured = []
    monkeypatch.setattr(module, "datetime", Monday)
    monkeypatch.setattr(module, "BlockingScheduler", FakeScheduler)
    Runtime(AppConfig("token", "123", "key"), tmp_path / "test.db", "fake").scheduler_starten()
    startup = [job for job in captured[0].jobs if job[1] == "date"]
    assert len(startup) == 1
    assert startup[0][0] == "zustellen"
    assert startup[0][2]["run_date"].hour == 8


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
