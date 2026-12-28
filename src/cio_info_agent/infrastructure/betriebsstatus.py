"""Summary of the operating state for the person who runs the application."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.persistence.sicherung import vorhandene_sicherungen
from cio_info_agent.infrastructure.prozess_sperre import laeuft
from cio_info_agent.infrastructure.runtime import (
    FEHLERNACHRICHT,
    ZUSTELLUNG_AB_STUNDE,
    Runtime,
)

# Longer than a weekend during which the computer is off.
_MAX_ALTER_SICHERUNG = timedelta(days=3)
_BRIEFING_TEXTE = {
    "versendet": "versendet",
    "bereit": "vorbereitet, noch nicht versendet",
    "versand_laeuft": "Zustellung unklar, bitte im Chat prüfen (siehe README)",
}


def ermittle_status(runtime: Runtime, jetzt: datetime) -> tuple[bool, str]:
    """Return whether everything works and a German text with one line per topic."""
    zeilen: list[tuple[bool, str]] = []
    for name, prozess in (("Scheduler", "scheduler"), ("Bot", "bot")):
        aktiv = laeuft(runtime.db_path, prozess)
        zeilen.append((aktiv, f"{name}: {'läuft' if aktiv else 'läuft nicht'}"))

    connection = create_connection(runtime.db_path)
    try:
        briefing = BriefingRepository(connection).lade(jetzt.date())
    finally:
        connection.close()
    faellig = jetzt.weekday() < 5 and jetzt.hour >= ZUSTELLUNG_AB_STUNDE
    gescheitert = briefing is not None and briefing[1] == FEHLERNACHRICHT
    if gescheitert:
        text = "nicht erstellt, nur die Fehlernachricht (siehe Protokoll)"
    elif briefing is not None:
        text = _BRIEFING_TEXTE.get(briefing[0], briefing[0])
    else:
        text = "fehlt" if faellig else "noch nicht fällig"
    versendet = briefing is not None and briefing[0] == "versendet" and not gescheitert
    zeilen.append((versendet or not faellig, f"Briefing {jetzt:%d.%m.%Y}: {text}"))

    sicherungen = vorhandene_sicherungen(runtime.sicherungsordner)
    letzte = sicherungen[-1].stem.removeprefix("cionews-") if sicherungen else "keine"
    aktuell = bool(sicherungen) and (
        jetzt.date() - date.fromisoformat(letzte) <= _MAX_ALTER_SICHERUNG
    )
    zeilen.append((aktuell, f"Letzte Sicherung: {letzte}"))

    for name, url in (
        ("Briefing", runtime.config.alarm_url_briefing), ("Bot", runtime.config.alarm_url_bot),
    ):
        zeilen.append((bool(url), f"Alarm {name}: {'eingerichtet' if url else 'nicht eingerichtet'}"))
    return (
        all(ok for ok, _ in zeilen),
        "\n".join(f"[{'OK' if ok else '!!'}] {text}" for ok, text in zeilen),
    )
