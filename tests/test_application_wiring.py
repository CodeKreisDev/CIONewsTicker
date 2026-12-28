"""Verify composition from a delivered briefing through Telegram's handler."""

import asyncio
from datetime import datetime
from types import SimpleNamespace

from telegram import Chat, MessageEntity, Update
from telegram import Message as TelegramMessage

import cio_info_agent.__main__ as main
from cio_info_agent.application.services.briefing_service import BriefingService
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore
from cio_info_agent.infrastructure.config import AppConfig
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.runtime import BERLIN, Runtime


def test_bot_resolves_a_sent_briefing_article_and_calls_source_and_llm(tmp_path, monkeypatch) -> None:
    now = datetime.now(BERLIN)
    db = tmp_path / "test.db"
    connection = create_connection(db)
    artikel = Artikel.eingegangen(
        Quelle.CIO_COM, "https://example.com/article", "Test article", now, now, "Public",
    ).bewerte(RelevanzScore(9))
    ArtikelRepository(connection).speichere(artikel)
    repo = BriefingRepository(connection)

    class LLM:
        def __init__(self, *args, **kwargs):
            pass

        def fasse_zusammen(self, titel, beschreibung):
            return "Enterprise IT & Cyber", "Kurzfassung"

        def vertiefe(self, titel, text):
            assert titel == "Test article" and text == "Öffentlicher Volltext"
            return "Vertiefte Analyse"

    class Source:
        def lade(self, link):
            assert link == "https://example.com/article"
            return "Öffentlicher Volltext"

    BriefingService(repo, LLM()).erstelle(now.date())
    assert repo.beanspruche(now.date())
    repo.versendet(now.date(), now)
    connection.close()

    class FakeApplication:
        def __init__(self):
            self.handler = None

        def add_handler(self, handler):
            self.handler = handler

        def add_error_handler(self, handler):
            pass

        def run_polling(self, **kwargs):
            assert kwargs["allowed_updates"] == ["message"]
            assert kwargs["bootstrap_retries"] == -1

    application = FakeApplication()

    class FakeBuilder:
        def token(self, value):
            return self

        def build(self):
            return application

    monkeypatch.setattr(main.Application, "builder", lambda: FakeBuilder())
    monkeypatch.setattr(main, "HttpArtikelQuelle", Source)
    monkeypatch.setattr(Runtime, "erstelle_llm", lambda self: LLM())
    main.starte_bot(Runtime(AppConfig("token", "123", "key"), db, "fake"))

    # Slash commands must reach the handler as well; Telegram marks them as commands.
    befehl = Update(1, message=TelegramMessage(
        1, now, Chat(123, "private"), text="/deepdive 1",
        entities=[MessageEntity(MessageEntity.BOT_COMMAND, 0, 9)],
    ))
    assert application.handler.check_update(befehl)

    class Message:
        text = "Deep Dive 1"
        replies = []

        async def reply_text(self, text):
            self.replies.append(text)

    message = Message()
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(type="private", id=123),
        effective_message=message,
    )
    asyncio.run(application.handler.callback(update, None))
    assert "Vertiefte Analyse" in message.replies[0]
