"""Composition root for scheduled ingestion, briefing creation and delivery."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.blocking import BlockingScheduler
from telegram import Bot
from telegram.error import BadRequest, ChatMigrated, Forbidden, InvalidToken, NetworkError, RetryAfter

from cio_info_agent.application.services.betroffenheit_service import BetroffenheitService
from cio_info_agent.application.services.briefing_auswahl import ist_vorrangige_warnung
from cio_info_agent.application.services.briefing_format import formatiere_briefing
from cio_info_agent.application.services.briefing_service import BriefingService
from cio_info_agent.application.services.hohe_warnungen_service import Abgleich, HoheWarnungenService
from cio_info_agent.application.services.ingestion_service import IngestionErgebnis, IngestionService
from cio_info_agent.application.services.scoring_service import ScoringService
from cio_info_agent.application.ports.llm_port import LLMPort
from cio_info_agent.infrastructure.bestand.bsi_produktdetails import BsiProduktdetails
from cio_info_agent.infrastructure.bestand.git_repository import GitRepositoryQuelle
from cio_info_agent.infrastructure.config import AppConfig, optional_env
from cio_info_agent.infrastructure.feeds.feedparser_adapter import FeedparserAdapter
from cio_info_agent.infrastructure.feeds.quellen_konfiguration import QUELLEN_FEED_URLS
from cio_info_agent.infrastructure.lebenszeichen import melde
from cio_info_agent.infrastructure.llm.openai_llm_adapter import OpenAILLMAdapter
from cio_info_agent.infrastructure.llm.anthropic_llm_adapter import AnthropicLLMAdapter
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.persistence.sicherung import sichere_einmal_taeglich

LOG = logging.getLogger(__name__)
BERLIN = ZoneInfo("Europe/Berlin")
ZUSTELLUNG_AB_STUNDE = 7
ZWEITER_VERSUCH = {"hour": 6, "minute": 45}
# A late briefing is better than a failure notice shortly before it is ready.
MAX_WARTEZEIT_SEKUNDEN = 30 * 60
FEHLERNACHRICHT = "Das Briefing konnte heute nicht erstellt werden. Bitte prüfe den Systembetrieb."


class _BotNichtBereitError(RuntimeError):
    """The bot could not be initialised, so no message was sent."""


def _sicher_nicht_zugestellt(exc: Exception) -> bool:
    """Return True only if Telegram certainly did not accept the message."""
    if isinstance(
        exc,
        (_BotNichtBereitError, BadRequest, ChatMigrated, Forbidden, InvalidToken, RetryAfter),
    ):
        return True
    # Without a connection the request never left this host. TimedOut is a
    # NetworkError as well, but a read timeout says nothing about delivery.
    return isinstance(exc, NetworkError) and isinstance(
        exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
    )


def _hinweis_nicht_abgeglichen(anzahl: int) -> str:
    if anzahl == 1:
        warnungen = "1 hohe BSI-Warnung konnte"
    else:
        warnungen = f"{anzahl} hohe BSI-Warnungen konnten"
    return (
        f"Hinweis: {warnungen} nicht mit dem eigenen System abgeglichen werden. "
        "Das wird nachgeholt."
    )


class Runtime:
    def __init__(
        self, config: AppConfig, db_path: str | Path, model: str,
        sicherungsordner: str | Path | None = None,
    ) -> None:
        self.config = config
        self.db_path = db_path
        self.sicherungsordner = sicherungsordner or Path(db_path).parent / "sicherungen"
        self.model = model
        self._vorbereitung_lock = Lock()
        self._zustellung_lock = Lock()

    def erstelle_llm(self) -> LLMPort:
        if self.config.llm_provider == "anthropic":
            return AnthropicLLMAdapter(self.config.llm_api_key, modell=self.model)
        if self.config.llm_provider == "openai":
            return OpenAILLMAdapter(self.config.llm_api_key, modell=self.model)
        raise ValueError("Unsupported LLM provider.")

    def _erstelle_scan(self, llm: LLMPort) -> BetroffenheitService | None:
        if not self.config.scan_repo_url:
            return None
        return BetroffenheitService(
            self._scan_quelle(), llm, BsiProduktdetails(),
        )

    def _scan_quelle(self) -> GitRepositoryQuelle:
        return GitRepositoryQuelle(
            self.config.scan_repo_url, Path(self.db_path).parent / "repo-scan",
        )

    def feeds_abrufen(self) -> None:
        """Store new feed entries without any LLM call.

        Some feeds only show the last few hours, so they are read more often
        than briefings are prepared.
        """
        if not self._vorbereitung_lock.acquire(blocking=False):
            LOG.info("Skipping feed run: a preparation is running")
            return
        try:
            connection = create_connection(self.db_path)
            try:
                self._ingestiere(ArtikelRepository(connection))
            finally:
                connection.close()
        finally:
            self._vorbereitung_lock.release()

    def vorbereiten(self, jetzt: datetime | None = None) -> None:
        if not self._vorbereitung_lock.acquire(blocking=False):
            LOG.warning("Skipping overlapping briefing preparation")
            return
        try:
            self._vorbereiten(jetzt or datetime.now(BERLIN))
        finally:
            self._vorbereitung_lock.release()

    @staticmethod
    def _ingestiere(artikel: ArtikelRepository) -> IngestionErgebnis:
        ergebnis = IngestionService(
            FeedparserAdapter(), artikel, QUELLEN_FEED_URLS,
        ).ingestiere_alle_quellen()
        for quelle in ergebnis.fehlgeschlagene_quellen:
            LOG.warning("Feed unavailable: %s", quelle.value)
        return ergebnis

    def _vorbereiten(self, jetzt: datetime, letzter_versuch: bool = False) -> None:
        """Prepare the briefing of the day once; requires the preparation lock.

        If all feeds or the LLM are down, only the last attempt falls back to the
        available articles. Earlier attempts store nothing, so that a later one
        can succeed; articles that were already scored are not scored again.
        """
        datum = jetzt.astimezone(BERLIN).date()
        connection = create_connection(self.db_path)
        try:
            artikel = ArtikelRepository(connection)
            briefings = BriefingRepository(connection)
            if briefings.existiert_fuer_datum(datum):
                return
            if briefings.gib_nicht_zugestellte_frei(datum):
                LOG.warning("An earlier briefing was never delivered; its articles are candidates again")
            ausgefallen = self._ingestiere(artikel).fehlgeschlagene_quellen
            if datum.weekday() >= 5:
                return
            alle_ausgefallen = len(ausgefallen) == len(QUELLEN_FEED_URLS)
            if alle_ausgefallen and not letzter_versuch:
                LOG.error("All feeds are unavailable; the preparation will be repeated")
                return

            llm = self.erstelle_llm()
            scan = self._erstelle_scan(llm)
            abgleich = HoheWarnungenService(briefings, scan).gleiche_ab(jetzt) if scan else Abgleich()
            ausstehend = abgleich.ausstehend
            scoring = ScoringService(llm, artikel).bewerte_und_filtere_alle(ausser=ausstehend)
            nicht_bewertet = len(scoring.fehlgeschlagene_artikel)
            hinweise = []
            if ausgefallen and not alle_ausgefallen:
                quellen = "1 Quelle war" if len(ausgefallen) == 1 else f"{len(ausgefallen)} Quellen waren"
                hinweise.append(f"Hinweis: {quellen} nicht erreichbar.")
            if ausstehend:
                LOG.error("%d high-severity advisories were not compared", len(ausstehend))
                # Only the night run is repeated for this: a lasting failure of the scan
                # must not leave the whole preparation to the time of delivery.
                if jetzt.astimezone(BERLIN).hour < ZWEITER_VERSUCH["hour"]:
                    LOG.error("The preparation will be repeated for them")
                    return
                hinweise.append(_hinweis_nicht_abgeglichen(len(ausstehend)))
            if abgleich.llm_ausgefallen and not (
                alle_ausgefallen or nicht_bewertet or scoring.verworfene_artikel
                or briefings.kandidaten()
            ):
                # "Nothing relevant" would be a false statement without any answer.
                raise RuntimeError("The LLM is unavailable and there is no other article.")
            if nicht_bewertet:
                LOG.error("Scoring failed for %d articles", nicht_bewertet)
                if scoring.llm_ausgefallen and not letzter_versuch:
                    LOG.error("LLM is unavailable; the preparation will be repeated")
                    return
                # Without a usable result, "nothing relevant" would be a false statement.
                kein_ergebnis = scoring.llm_ausgefallen or not (
                    scoring.verworfene_artikel or alle_ausgefallen
                )
                kandidaten = briefings.kandidaten()
                abgeglichen = briefings.abgeglichene_kandidaten()
                nur_warnungen = all(ist_vorrangige_warnung(a, abgeglichen) for a in kandidaten)
                # These warnings need no LLM; the last attempt delivers them anyway.
                if kein_ergebnis and nur_warnungen and not (kandidaten and letzter_versuch):
                    raise RuntimeError("Scoring failed and there is no relevant article.")
                artikel_text = (
                    "1 Artikel konnte" if nicht_bewertet == 1 else f"{nicht_bewertet} Artikel konnten"
                )
                hinweise.append(f"Hinweis: {artikel_text} nicht bewertet werden.")
            if not BriefingService(briefings, llm, scan).erstelle(
                datum, alle_ausgefallen, " ".join(hinweise), letzter_versuch,
                nachrichten_unvollstaendig=nicht_bewertet > 0,
            ):
                LOG.warning("This preparation stored no briefing for %s", datum)
        finally:
            connection.close()

    def zustellen(self, jetzt: datetime | None = None) -> None:
        """Deliver the briefing of the day; safe to call repeatedly.

        Every weekday leads to exactly one message. If no briefing was
        prepared, one is created first, or a failure notice in its place.
        """
        jetzt = (jetzt or datetime.now(BERLIN)).astimezone(BERLIN)
        # The hour matters for a job that runs late, after midnight.
        if jetzt.weekday() >= 5 or jetzt.hour < ZUSTELLUNG_AB_STUNDE:
            return
        if not self._zustellung_lock.acquire(blocking=False):
            LOG.info("Skipping overlapping briefing delivery")
            return
        try:
            self._zustellen(jetzt)
        finally:
            self._zustellung_lock.release()

    def _zustellen(self, jetzt: datetime) -> None:
        datum = jetzt.date()
        connection = create_connection(self.db_path)
        try:
            repo = BriefingRepository(connection)
            if not repo.existiert_fuer_datum(datum):
                # A notebook may have no network right after waking up. A briefing
                # prepared now would only report outages, and could not be sent either.
                if not self._telegram_erreichbar():
                    LOG.warning("Telegram is unreachable; the preparation waits for the next run")
                    return
                self._hole_vorbereitung_nach(repo, jetzt)
            briefing = repo.lade(datum)
            if briefing is None:
                raise RuntimeError("Failed to persist fallback briefing.")
            status, leertext, eintraege = briefing
            if status != "bereit":
                LOG.debug("Briefing for %s has delivery state %s", datum, status)
                return
            nachricht = formatiere_briefing(
                datum, leertext, eintraege, repo.warnungen(datum), repo.betroffenheit(datum),
            )
            if not repo.beanspruche(datum):
                return
            try:
                asyncio.run(self._sende(nachricht))
            except Exception as exc:
                ursache = type(exc.__cause__).__name__
                if _sicher_nicht_zugestellt(exc):
                    repo.freigeben(datum)
                    LOG.error(
                        "Telegram delivery failed and will be repeated: %s (cause: %s)",
                        type(exc).__name__, ursache,
                    )
                else:
                    # The remote API may have accepted the message. Keep the uncertain
                    # state for an operator rather than send a duplicate.
                    LOG.error(
                        "Telegram delivery has an uncertain outcome and is not repeated: "
                        "%s (cause: %s)", type(exc).__name__, ursache,
                    )
                return
            repo.versendet(datum, datetime.now(BERLIN))
        finally:
            connection.close()

    def _hole_vorbereitung_nach(self, repo: BriefingRepository, jetzt: datetime) -> None:
        """Make sure that a briefing exists: wait for a running preparation or run one.

        Afterwards a briefing or the failure notice is stored, so repeated
        deliveries never prepare again.
        """
        datum = jetzt.date()
        hat_lock = self._vorbereitung_lock.acquire(timeout=MAX_WARTEZEIT_SEKUNDEN)
        try:
            if hat_lock:
                try:
                    self._vorbereiten(jetzt, letzter_versuch=True)
                except Exception:
                    LOG.exception("Preparation before delivery failed")
            else:
                LOG.error("Preparation is still running; delivery no longer waits for it")
            if not repo.existiert_fuer_datum(datum):
                LOG.error("No prepared briefing for %s", datum)
                repo.erstelle(datum, [], (), FEHLERNACHRICHT)
        finally:
            if hat_lock:
                self._vorbereitung_lock.release()

    def _telegram_erreichbar(self) -> bool:
        async def verbinde() -> None:
            async with Bot(self.config.telegram_bot_token):
                pass

        try:
            asyncio.run(verbinde())
        except Exception as exc:
            LOG.warning("Telegram check failed: %s", type(exc).__name__)
            return False
        return True

    def pflegen(self, jetzt: datetime | None = None) -> None:
        """Report the state of today's briefing to the monitor and back up the database.

        Both depend only on the stored state, so a missed run is made up for by the
        next one. The short interval has a second purpose: it limits how long the
        scheduler oversleeps after standby, because Windows stops its timers then.
        """
        jetzt = (jetzt or datetime.now(BERLIN)).astimezone(BERLIN)
        try:
            if sichere_einmal_taeglich(self.db_path, self.sicherungsordner, jetzt.date()):
                LOG.info("Database backup created")
        except (OSError, sqlite3.Error):
            LOG.exception("Database backup failed")
        self._melde_briefing(jetzt)

    def _melde_briefing(self, jetzt: datetime) -> None:
        if jetzt.weekday() >= 5 or not self.config.alarm_url_briefing:
            return
        connection = create_connection(self.db_path)
        try:
            briefing = BriefingRepository(connection).lade(jetzt.date())
        finally:
            connection.close()
        # Without a report the monitor raises the alarm by itself.
        if briefing is not None and briefing[0] == "versendet":
            melde(self.config.alarm_url_briefing, erfolgreich=briefing[1] != FEHLERNACHRICHT)

    async def _sende(self, nachricht: str) -> None:
        initialisiert = False
        try:
            async with Bot(self.config.telegram_bot_token) as bot:
                initialisiert = True
                await bot.send_message(
                    chat_id=self.config.telegram_chat_id,
                    text=nachricht,
                    parse_mode="MarkdownV2",
                    disable_web_page_preview=True,
                )
        except Exception as exc:
            if not initialisiert:
                raise _BotNichtBereitError("Bot initialisation failed.") from exc
            raise

    def scheduler_starten(self) -> None:
        # A scan that was killed may have left its copy of the source code behind.
        self._scan_quelle().loesche_kopie()
        scheduler = BlockingScheduler(timezone=BERLIN)
        # Jobs that are due while the host sleeps or is busy still run later.
        cron = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 3 * 3600}
        scheduler.add_job(self.vorbereiten, "cron", hour=4, minute=0, id="ingestion", **cron)
        scheduler.add_job(
            self.vorbereiten, "cron", day_of_week="mon-fri", id="ingestion_retry",
            **ZWEITER_VERSUCH, **cron,
        )
        scheduler.add_job(
            self.feeds_abrufen, "cron", hour="1-23/2", minute=30, id="feed_abruf", **cron,
        )
        # Repeated for the rest of the day, so that a Telegram outage only delays
        # the message. Once it is sent, a run ends without doing anything.
        scheduler.add_job(
            self.zustellen, "cron", day_of_week="mon-fri", hour=f"{ZUSTELLUNG_AB_STUNDE}-23",
            minute="*/5", id="zustellung", **cron,
        )
        scheduler.add_job(self.pflegen, "cron", minute="*/5", id="pflege", **cron)
        jetzt = datetime.now(BERLIN)
        if jetzt.weekday() < 5 and jetzt.hour >= ZUSTELLUNG_AB_STUNDE:
            scheduler.add_job(
                self.zustellen, "date", run_date=jetzt, id="startup_delivery",
                misfire_grace_time=300,
            )
        elif jetzt.weekday() < 5 and jetzt.hour >= 4:
            scheduler.add_job(
                self.vorbereiten, "date", run_date=jetzt, id="startup_preparation",
                misfire_grace_time=300,
            )
        scheduler.start()


def runtime_aus_umgebung() -> Runtime:
    config = AppConfig.from_env()
    standard_model = "claude-haiku-4-5" if config.llm_provider == "anthropic" else "gpt-5.6-luna"
    model = os.environ.get("LLM_MODEL", standard_model).strip()
    if not model:
        raise ValueError("LLM_MODEL must not be blank.")
    return Runtime(
        config,
        optional_env("CIO_DB_PATH") or Path("data") / "cionews.db",
        model,
        optional_env("CIO_BACKUP_DIR") or None,
    )
