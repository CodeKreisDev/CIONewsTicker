"""Telegram message handling with a private-chat whitelist."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable

from telegram import Update
from telegram.ext import ContextTypes

from cio_info_agent.application.services.briefing_format import begrenze_utf16
from cio_info_agent.interfaces.telegram_bot.access_control import is_whitelisted

LOG = logging.getLogger(__name__)
_COMMAND = re.compile(r"^(?:deep\s+dive|/deepdive(?:@\w+)?)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)


def erstelle_handler(
    chat_id: str, beantworte: Callable[[str], str],
) -> Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]:
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        message = update.effective_message
        if (
            chat is None or chat.type != "private" or message is None
            or not is_whitelisted(chat.id, chat_id)
        ):
            LOG.info("Ignored unauthorised or non-private Telegram update")
            return
        text = (message.text or "").strip()
        if text.lower().split("@", 1)[0] == "/start":
            await message.reply_text("Sende „Deep Dive 1“, einen Titel oder einen Link aus dem heutigen Briefing.")
            return
        match = _COMMAND.fullmatch(text)
        if match is None:
            return
        referenz = (match.group(1) or "").strip()
        if not referenz:
            await message.reply_text("Bitte gib eine Nummer, einen Titel oder einen Link aus dem heutigen Briefing an.")
            return
        try:
            antwort = await asyncio.to_thread(beantworte, referenz)
        except Exception as exc:
            LOG.error("Deep dive failed: %s", type(exc).__name__)
            antwort = "Der Deep Dive konnte wegen eines technischen Fehlers nicht erstellt werden."
        if len(antwort.encode("utf-16-le")) // 2 > 4000:
            antwort = begrenze_utf16(antwort, 3970) + "\n\n[Antwort gekürzt]"
        await message.reply_text(antwort)

    return handler
