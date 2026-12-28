"""Entrypoint for the scheduler and Telegram long-polling listener."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from telegram.error import TelegramError
from telegram.ext import Application, MessageHandler, filters

from cio_info_agent.application.services.deep_dive import DeepDiveService
from cio_info_agent.infrastructure.betriebsstatus import ermittle_status
from cio_info_agent.infrastructure.config import MissingConfigError
from cio_info_agent.infrastructure.lebenszeichen import melde
from cio_info_agent.infrastructure.logging_config import configure_logging
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.prozess_sperre import (
    ProzessLaeuftBereitsError,
    ProzessSperre,
)
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime, runtime_aus_umgebung
from cio_info_agent.infrastructure.web.http_artikel_quelle import HttpArtikelQuelle
from cio_info_agent.interfaces.telegram_bot.handler import erstelle_handler

LOG = logging.getLogger(__name__)
LEBENSZEICHEN_SEKUNDEN = 5 * 60
# A status query holds the lock for a moment; it must not prevent the start.
SPERRE_WARTEZEIT_SEKUNDEN = 5


async def melde_regelmaessig(bot, url: str) -> None:
    """Report signs of life while the event loop runs and Telegram answers."""
    while True:
        try:
            await bot.get_me()
        except TelegramError as exc:
            LOG.warning("Telegram check failed: %s", type(exc).__name__)
        else:
            await asyncio.to_thread(melde, url)
        await asyncio.sleep(LEBENSZEICHEN_SEKUNDEN)


def starte_bot(runtime: Runtime) -> None:
    def beantworte(referenz: str) -> str:
        connection = create_connection(runtime.db_path)
        try:
            service = DeepDiveService(
                BriefingRepository(connection),
                HttpArtikelQuelle(),
                runtime.erstelle_llm(),
            )
            return service.beantworte(referenz, datetime.now(BERLIN).date())
        finally:
            connection.close()

    async def fehler_handler(update, context) -> None:
        LOG.error("Telegram listener error: %s", type(context.error).__name__)

    lebenszeichen: list[asyncio.Task] = []

    async def nach_start(application) -> None:
        if runtime.config.alarm_url_bot:
            lebenszeichen.append(asyncio.create_task(
                melde_regelmaessig(application.bot, runtime.config.alarm_url_bot),
            ))

    async def nach_ende(application) -> None:
        for aufgabe in lebenszeichen:
            aufgabe.cancel()
            with suppress(asyncio.CancelledError):
                await aufgabe

    application = Application.builder().token(runtime.config.telegram_bot_token).build()
    application.post_init = nach_start
    application.post_stop = nach_ende
    application.add_handler(MessageHandler(filters.TEXT, erstelle_handler(runtime.config.telegram_chat_id, beantworte)))
    application.add_error_handler(fehler_handler)
    application.run_polling(allowed_updates=["message"], bootstrap_retries=-1)


def main() -> None:
    parser = argparse.ArgumentParser(description="CIO news briefing and Telegram bot")
    parser.add_argument("process", choices=("scheduler", "bot", "status"))
    parser.add_argument("--log-dir", type=Path, help="also write the log to a file in this folder")
    args = parser.parse_args()
    configure_logging(args.log_dir / f"{args.process}.log" if args.log_dir else None)
    try:
        _starte(args.process)
    except MissingConfigError as exc:
        LOG.critical("Required environment variable is not set: %s", exc.env_var_name)
        raise
    except Exception:
        # Without a console, the log is the only trace of a failed start.
        LOG.exception("The process %s ended with an error", args.process)
        raise


def _starte(prozess: str) -> None:
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    runtime = runtime_aus_umgebung()
    if prozess == "status":
        in_ordnung, text = ermittle_status(runtime, datetime.now(BERLIN))
        print(text)
        sys.exit(0 if in_ordnung else 1)
    try:
        with ProzessSperre(runtime.db_path, prozess, SPERRE_WARTEZEIT_SEKUNDEN):
            LOG.info("Starting the process %s", prozess)
            if prozess == "scheduler":
                runtime.scheduler_starten()
            else:
                starte_bot(runtime)
    except ProzessLaeuftBereitsError:
        LOG.error("The process %s is already running", prozess)
        sys.exit(1)


if __name__ == "__main__":
    main()
