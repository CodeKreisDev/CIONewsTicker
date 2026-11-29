"""Composition root for scheduled ingestion, briefing creation and delivery."""

from __future__ import annotations

import asyncio
import logging
import os
from threading import Lock
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from telegram import Bot
from telegram.error import TelegramError

from cio_info_agent.application.services.briefing_format import formatiere_briefing
from cio_info_agent.application.services.briefing_service import BriefingService
from cio_info_agent.application.services.ingestion_service import IngestionService
from cio_info_agent.application.services.scoring_service import ScoringService
from cio_info_agent.application.ports.llm_port import LLMPort
from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.feeds.feedparser_adapter import FeedparserAdapter
from cio_info_agent.infrastructure.feeds.quellen_konfiguration import QUELLEN_FEED_URLS
from cio_info_agent.infrastructure.llm.openai_llm_adapter import OpenAILLMAdapter
from cio_info_agent.infrastructure.llm.anthropic_llm_adapter import AnthropicLLMAdapter
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection

LOG = logging.getLogger(__name__)
BERLIN = ZoneInfo("Europe/Berlin")


class Runtime:
    def __init__(self, config: AppConfig, db_path: str | Path, model: str) -> None:
        self.config = config
        self.db_path = db_path
        self.model = model
        self._vorbereitung_lock = Lock()

    def erstelle_llm(self) -> LLMPort:
        if self.config.llm_provider == "anthropic":
            return AnthropicLLMAdapter(self.config.llm_api_key, modell=self.model)
        if self.config.llm_provider == "openai":
            return OpenAILLMAdapter(self.config.llm_api_key, modell=self.model)
        raise ValueError("Unsupported LLM provider.")

    def vorbereiten(self, jetzt: datetime | None = None) -> None:
        if not self._vorbereitung_lock.acquire(blocking=False):
            LOG.warning("Skipping overlapping briefing preparation")
            return
        try:
            self._vorbereiten(jetzt)
        finally:
            self._vorbereitung_lock.release()

    def _vorbereiten(self, jetzt: datetime | None = None) -> None:
        jetzt = jetzt or datetime.now(BERLIN)
        datum = jetzt.astimezone(BERLIN).date()
        connection = create_connection(self.db_path)
        try:
            artikel = ArtikelRepository(connection)
            briefings = BriefingRepository(connection)
            if briefings.existiert_fuer_datum(datum):
                return
            feeds = IngestionService(
                FeedparserAdapter(), artikel, QUELLEN_FEED_URLS, briefings.wiederaufnehmen,
            )
            ergebnis = feeds.ingestiere_alle_quellen()
            for quelle in ergebnis.fehlgeschlagene_quellen:
                LOG.warning("Feed unavailable: %s", quelle.value)
            if datum.weekday() >= 5:
                return
            llm = self.erstelle_llm()
            alle_ausgefallen = len(ergebnis.fehlgeschlagene_quellen) == len(QUELLEN_FEED_URLS)
            if alle_ausgefallen:
                briefings.erstelle(
                    datum, [], (),
                    "Kein relevantes Briefing heute. Hinweis: Alle Nachrichtenquellen waren nicht erreichbar.",
                )
            else:
                scoring = ScoringService(llm, artikel).bewerte_und_filtere_alle()
                if scoring.fehlgeschlagene_artikel:
                    LOG.error("Scoring failed for %d articles", len(scoring.fehlgeschlagene_artikel))
                if scoring.fehlgeschlagene_artikel and not briefings.kandidaten():
                    raise RuntimeError("Scoring failed and produced no briefing candidates.")
                else:
                    hinweise = []
                    if ergebnis.fehlgeschlagene_quellen:
                        hinweise.append(
                            f"Hinweis: {len(ergebnis.fehlgeschlagene_quellen)} Quellen waren nicht erreichbar."
                        )
                    if scoring.fehlgeschlagene_artikel:
                        hinweise.append(
                            f"Hinweis: {len(scoring.fehlgeschlagene_artikel)} Artikel konnten nicht bewertet werden."
                        )
                    BriefingService(briefings, llm).erstelle(datum, hinweis=" ".join(hinweise))
        finally:
            connection.close()

    def zustellen(self, jetzt: datetime | None = None) -> None:
        jetzt = jetzt or datetime.now(BERLIN)
        datum = jetzt.astimezone(BERLIN).date()
        if datum.weekday() >= 5:
            return
        connection = create_connection(self.db_path)
        try:
            repo = BriefingRepository(connection)
            briefing = repo.lade(datum)
            if briefing is None:
                LOG.error("No prepared briefing for %s", datum)
                repo.erstelle(
                    datum, [], (),
                    "Das Briefing konnte heute nicht erstellt werden. Bitte prüfe den Systembetrieb.",
                )
                briefing = repo.lade(datum)
            if briefing is None:
                raise RuntimeError("Failed to persist fallback briefing.")
            if briefing[0] != "bereit":
                LOG.info("Briefing for %s has delivery state %s", datum, briefing[0])
                return
            nachricht = formatiere_briefing(briefing[1], briefing[2])
            if not repo.beanspruche(datum):
                return
            try:
                asyncio.run(self._sende(nachricht))
            except TelegramError as exc:
                # The remote API may have accepted the message despite a timeout.
                # Keep the uncertain state for an operator rather than duplicate it.
                LOG.error("Telegram delivery failed or has an uncertain outcome: %s", type(exc).__name__)
                return
            repo.versendet(datum, datetime.now(BERLIN))
        finally:
            connection.close()

    async def _sende(self, nachricht: str) -> None:
        async with Bot(self.config.telegram_bot_token) as bot:
            await bot.send_message(
                chat_id=self.config.telegram_chat_id,
                text=nachricht,
                parse_mode="MarkdownV2",
                disable_web_page_preview=True,
            )

    def scheduler_starten(self) -> None:
        scheduler = BlockingScheduler(timezone=BERLIN)
        scheduler.add_job(self.vorbereiten, "cron", hour=4, minute=0, id="ingestion", max_instances=1)
        scheduler.add_job(
            self.vorbereiten, "cron", day_of_week="mon-fri", hour=6, minute=45,
            id="ingestion_retry", max_instances=1,
        )
        scheduler.add_job(
            self.zustellen, "cron", day_of_week="mon-fri", hour=7, minute=0,
            id="zustellung", max_instances=1,
        )
        jetzt = datetime.now(BERLIN)
        if jetzt.weekday() < 5 and jetzt.hour >= 7:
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
    standard_model = "claude-haiku-4-5" if config.llm_provider == "anthropic" else "gpt-4o-mini"
    model = os.environ.get("LLM_MODEL", standard_model).strip()
    if not model:
        raise ValueError("LLM_MODEL must not be blank.")
    return Runtime(
        config,
        os.environ.get("CIO_DB_PATH", str(Path("data") / "cionews.db")),
        model,
    )
