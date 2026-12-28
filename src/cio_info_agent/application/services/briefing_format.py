"""Telegram-safe rendering of a persisted briefing."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Sequence

from cio_info_agent.domain.artikel.link import ist_gueltiger_artikel_link
from cio_info_agent.domain.briefing.briefing import MAX_ZUSAMMENFASSUNG_ZEICHEN, Kategorie

if TYPE_CHECKING:
    from cio_info_agent.application.services.briefing_service import BriefingEintrag
    from cio_info_agent.domain.artikel.artikel import Artikel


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


def warnungstitel(titel: str) -> str:
    """Return the title of a critical warning as shown under its own heading."""
    ohne_stufe = re.sub(r"\s*\[kritisch\]\s*", " ", titel, flags=re.IGNORECASE).strip()
    return begrenze_utf16(ohne_stufe or titel, 100)


def sichtbare_laenge(nachricht: str) -> int:
    """Return the UTF-16 units that Telegram counts: without markup and link targets."""
    # Every literal special character is escaped, so all others are markup.
    sichtbar = re.sub(
        r"\\(.)|\]\((?:\\.|[^\\)])*\)|[*\[]", lambda treffer: treffer.group(1) or "", nachricht,
    )
    return len(sichtbar.encode("utf-16-le")) // 2


def _link(titel: str, url: str) -> str:
    if not ist_gueltiger_artikel_link(url):
        raise ValueError("Briefing article has an invalid URL.")
    ziel = url.replace("\\", "\\\\").replace(")", "\\)")
    return f"[{_escape(titel)}]({ziel})"


def formatiere_briefing(
    leertext: str, eintraege: list[BriefingEintrag], warnungen: Sequence[Artikel] = (),
) -> str:
    if not eintraege and not warnungen:
        return _escape(leertext)
    teile = ["*Dein CIO\\-Briefing*"]
    if warnungen:
        teile.append("\n*Kritische BSI\\-Warnungen*")
        teile.extend(f"• {_link(warnungstitel(a.titel), a.link)}" for a in warnungen)
    if leertext:
        teile.append(("\n" if warnungen else "") + _escape(leertext))
    for kategorie in (k.value for k in Kategorie):
        passende = [(i, e) for i, e in enumerate(eintraege, 1) if e.kategorie == kategorie]
        if not passende:
            continue
        teile.append(f"\n*{_escape(kategorie)}*")
        for nummer, eintrag in passende:
            link = _link(sichtbarer_titel(eintrag.artikel.titel), eintrag.artikel.link)
            text = _escape(begrenze_utf16(eintrag.zusammenfassung, MAX_ZUSAMMENFASSUNG_ZEICHEN))
            teile.append(f"{nummer}\\. {link}\n{text}")
    return "\n".join(teile)
