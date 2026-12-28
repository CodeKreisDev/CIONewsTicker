"""Entrypoint for the scheduler and Telegram long-polling listener."""

from __future__ import annotations

import argparse
import logging
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from telegram.ext import Application, MessageHandler, filters

from cio_info_agent.application.services.deep_dive import DeepDiveService
from cio_info_agent.infrastructure.logging_config import configure_logging
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime, runtime_aus_umgebung
from cio_info_agent.infrastructure.web.http_artikel_quelle import HttpArtikelQuelle
from cio_info_agent.interfaces.telegram_bot.handler import erstelle_handler

LOG = logging.getLogger(__name__)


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

    application = Application.builder().token(runtime.config.telegram_bot_token).build()
    application.add_handler(MessageHandler(filters.TEXT, erstelle_handler(runtime.config.telegram_chat_id, beantworte)))
    application.add_error_handler(fehler_handler)
    application.run_polling(allowed_updates=["message"], bootstrap_retries=-1)


def main() -> None:
    parser = argparse.ArgumentParser(description="CIO news briefing and Telegram bot")
    parser.add_argument("process", choices=("scheduler", "bot"))
    args = parser.parse_args()
    configure_logging()
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    runtime = runtime_aus_umgebung()
    if args.process == "scheduler":
        runtime.scheduler_starten()
    else:
        starte_bot(runtime)


if __name__ == "__main__":
    main()
