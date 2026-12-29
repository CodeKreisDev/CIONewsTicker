"""Telegram-safe rendering of a persisted briefing."""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING, Mapping, Sequence

from cio_info_agent.domain.artikel.kritikalitaet import Kritikalitaet, ohne_kritikalitaet
from cio_info_agent.domain.artikel.link import ist_gueltiger_artikel_link
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore
from cio_info_agent.domain.betroffenheit.betroffenheit import Betroffenheit, BetroffenheitStufe
from cio_info_agent.domain.briefing.briefing import MAX_ZUSAMMENFASSUNG_ZEICHEN, Kategorie

if TYPE_CHECKING:
    from cio_info_agent.application.services.briefing_service import BriefingEintrag
    from cio_info_agent.domain.artikel.artikel import Artikel
    from cio_info_agent.domain.artikel.artikel_id import ArtikelId

_WOCHENTAGE = (
    "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag",
)
_SYMBOL_JE_KATEGORIE = {Kategorie.REAL_ESTATE_ESG: "🏢", Kategorie.ENTERPRISE_IT_CYBER: "💻"}
_SYMBOL_JE_STUFE = {
    Kritikalitaet.KRITISCH: "🔴",
    Kritikalitaet.HOCH: "🟠",
    Kritikalitaet.MITTEL: "🟡",
    Kritikalitaet.NIEDRIG: "🟢",
}
_UEBERSCHRIFT_JE_WARNSTUFE = {
    Kritikalitaet.KRITISCH: "Kritische BSI-Warnungen",
    Kritikalitaet.HOCH: "Hohe BSI-Warnungen zum eigenen System",
}
_SYMBOL_JE_BETROFFENHEIT = {
    BetroffenheitStufe.BETROFFEN: "🛑",
    BetroffenheitStufe.ZU_PRUEFEN: "⚠️",
    BetroffenheitStufe.ERWAEHNT: "🔎",
    BetroffenheitStufe.KEIN_TREFFER: "✅",
    BetroffenheitStufe.NICHT_GEPRUEFT: "❔",
}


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


def nachrichtentitel(titel: str) -> str:
    """Return the title of an article as shown above its rating."""
    return sichtbarer_titel(ohne_kritikalitaet(titel))


def warnungstitel(titel: str) -> str:
    """Return the title of a warning as shown under its own heading."""
    return begrenze_utf16(ohne_kritikalitaet(titel), 100)


def sichtbare_laenge(nachricht: str) -> int:
    """Return the UTF-16 units that Telegram counts: without markup and link targets."""
    # Every literal special character is escaped, so all others are markup.
    sichtbar = re.sub(
        r"\\(.)|\]\((?:\\.|[^\\)])*\)|[*\[>]", lambda treffer: treffer.group(1) or "", nachricht,
    )
    return len(sichtbar.encode("utf-16-le")) // 2


def _link(titel: str, url: str) -> str:
    if not ist_gueltiger_artikel_link(url):
        raise ValueError("Briefing article has an invalid URL.")
    ziel = url.replace("\\", "\\\\").replace(")", "\\)")
    return f"[{_escape(titel)}]({ziel})"


def _bewertung(score: RelevanzScore | None, stufe: Kritikalitaet | None) -> str:
    """Return the line with the relevance score and, for BSI advisories, the severity."""
    teile = []
    if score is not None:
        teile.append(f"⭐ Relevanz {score.wert}/10")
    if stufe is not None:
        teile.append(f"{_SYMBOL_JE_STUFE[stufe]} Kritikalität {stufe.value}")
    return _escape(" · ".join(teile))


def _scan_zeile(betroffenheit: Betroffenheit | None) -> str:
    if betroffenheit is None:
        return ""
    return _escape(f"{_SYMBOL_JE_BETROFFENHEIT[betroffenheit.stufe]} {betroffenheit.text}")


def _warnung(artikel: Artikel, betroffenheit: Betroffenheit | None) -> str:
    zeile = f"• {_link(warnungstitel(artikel.titel), artikel.link)}"
    scan = _scan_zeile(betroffenheit)
    return f"{zeile}\n{scan}" if scan else zeile


def _nachricht(nummer: int, eintrag: BriefingEintrag, betroffenheit: Betroffenheit | None) -> str:
    artikel = eintrag.artikel
    text = begrenze_utf16(eintrag.zusammenfassung, MAX_ZUSAMMENFASSUNG_ZEICHEN)
    zeilen = [
        f"*{nummer}\\. {_link(nachrichtentitel(artikel.titel), artikel.link)}*",
        _bewertung(artikel.relevanz_score, artikel.kritikalitaet),
        _scan_zeile(betroffenheit),
        # Every line of a quote needs its own marker.
        *(f">{_escape(zeile)}" for zeile in text.splitlines()),
    ]
    return "\n".join(zeile for zeile in zeilen if zeile)


def formatiere_briefing(
    datum: date, leertext: str, eintraege: list[BriefingEintrag],
    warnungen: Sequence[Artikel] = (),
    betroffenheit: Mapping[ArtikelId, Betroffenheit] | None = None,
) -> str:
    betroffenheit = betroffenheit or {}
    tag = f"{_WOCHENTAGE[datum.weekday()]}, {datum:%d.%m.%Y}"
    bloecke = [f"📰 *Dein CIO\\-Briefing*\n{_escape(tag)}"]
    for stufe, ueberschrift in _UEBERSCHRIFT_JE_WARNSTUFE.items():
        passende = [_warnung(a, betroffenheit.get(a.id)) for a in warnungen if a.kritikalitaet == stufe]
        if passende:
            # By rule, all of them have the highest score.
            bewertung = _bewertung(RelevanzScore.hoechster(), stufe)
            bloecke.append("\n".join([f"🚨 *{_escape(ueberschrift)}*", bewertung, *passende]))
    for kategorie in Kategorie:
        passende = [
            _nachricht(i, e, betroffenheit.get(e.artikel.id))
            for i, e in enumerate(eintraege, 1) if e.kategorie == kategorie.value
        ]
        if passende:
            ueberschrift = f"{_SYMBOL_JE_KATEGORIE[kategorie]} *{_escape(kategorie.value)}*"
            bloecke.extend([ueberschrift, *passende])
    if leertext:
        bloecke.append(f"ℹ️ {_escape(leertext)}")
    return "\n\n".join(bloecke)
