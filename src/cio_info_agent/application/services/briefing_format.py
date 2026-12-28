"""Telegram-safe rendering of a persisted briefing."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from cio_info_agent.domain.artikel.link import ist_gueltiger_artikel_link
from cio_info_agent.domain.briefing.briefing import MAX_ZUSAMMENFASSUNG_ZEICHEN, Kategorie

if TYPE_CHECKING:
    from cio_info_agent.application.services.briefing_service import BriefingEintrag


def _escape(text: str) -> str:
    return re.sub(r"([_*\[\]()~`>#+\-=|{}.!\\])", r"\\\1", text)


def begrenze_utf16(text: str, limit: int) -> str:
    """Bound visible text in Telegram's UTF-16 units without splitting a character."""
    if limit < 1:
        raise ValueError("Text limit must be positive.")
    verbleibend = limit
    teile = []
    for zeichen in text:
        einheiten = 2 if ord(zeichen) > 0xFFFF else 1
        if einheiten > verbleibend:
            break
        teile.append(zeichen)
        verbleibend -= einheiten
    if len(teile) < len(text):
        return "".join(teile[:-1]) + "…" if teile else "…"
    return "".join(teile)


def sichtbarer_titel(titel: str) -> str:
    return begrenze_utf16(titel, 120)


def formatiere_briefing(leertext: str, eintraege: list[BriefingEintrag]) -> str:
    if not eintraege:
        return _escape(leertext)
    teile = ["*Dein CIO\\-Briefing*"]
    if leertext:
        teile.append(_escape(leertext))
    for kategorie in (k.value for k in Kategorie):
        passende = [(i, e) for i, e in enumerate(eintraege, 1) if e.kategorie == kategorie]
        if not passende:
            continue
        teile.append(f"\n*{_escape(kategorie)}*")
        for nummer, eintrag in passende:
            titel = _escape(sichtbarer_titel(eintrag.artikel.titel))
            url = eintrag.artikel.link
            if not ist_gueltiger_artikel_link(url):
                raise ValueError("Briefing article has an invalid URL.")
            link = url.replace("\\", "\\\\").replace(")", "\\)")
            text = _escape(begrenze_utf16(eintrag.zusammenfassung, MAX_ZUSAMMENFASSUNG_ZEICHEN))
            teile.append(f"{nummer}\\. [{titel}]({link})\n{text}")
    return "\n".join(teile)
