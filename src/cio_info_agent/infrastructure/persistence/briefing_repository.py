"""SQLite persistence for atomic briefing preparation and delivery state."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

from cio_info_agent.application.services.briefing_service import BriefingEintrag
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.briefing.briefing import Briefing, BriefingPosition, Kategorie
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository


class BriefingRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._artikel = ArtikelRepository(connection)
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS briefing (
                datum TEXT PRIMARY KEY,
                leertext TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'bereit',
                versendet_am TEXT
            );
            CREATE TABLE IF NOT EXISTS briefing_eintrag (
                datum TEXT NOT NULL REFERENCES briefing(datum),
                position INTEGER NOT NULL,
                artikel_id TEXT NOT NULL REFERENCES artikel(id),
                kategorie TEXT NOT NULL,
                zusammenfassung TEXT NOT NULL,
                PRIMARY KEY (datum, position),
                UNIQUE (datum, artikel_id)
            );
            CREATE INDEX IF NOT EXISTS idx_artikel_status ON artikel(status);
            """
        )

    def existiert_fuer_datum(self, datum: date) -> bool:
        return self._connection.execute(
            "SELECT 1 FROM briefing WHERE datum = ?", (datum.isoformat(),)
        ).fetchone() is not None

    def kandidaten(self) -> list[Artikel]:
        return self._artikel.lies_alle_mit_status(ArtikelStatus.BEWERTET)

    def erstelle(
        self, datum: date, eintraege: list[BriefingEintrag],
        nicht_ausgewaehlt: tuple[Artikel, ...], leertext: str,
    ) -> None:
        briefing = Briefing(
            datum,
            tuple(
                BriefingPosition(e.artikel.id, Kategorie(e.kategorie), e.zusammenfassung)
                for e in eintraege
            ),
            leertext,
        )
        with self._connection:
            self._connection.execute(
                "INSERT INTO briefing (datum, leertext) VALUES (?, ?)",
                (briefing.datum.isoformat(), briefing.leertext),
            )
            for position, eintrag in enumerate(eintraege, 1):
                self._transition(eintrag.artikel)
                self._connection.execute(
                    "INSERT INTO briefing_eintrag VALUES (?, ?, ?, ?, ?)",
                    (datum.isoformat(), position, eintrag.artikel.id.wert,
                     eintrag.kategorie, eintrag.zusammenfassung),
                )
            for artikel in nicht_ausgewaehlt:
                self._transition(artikel)

    def _transition(self, artikel: Artikel) -> None:
        cursor = self._connection.execute(
            "UPDATE artikel SET status = ? WHERE id = ? AND status = ?",
            (artikel.status.value, artikel.id.wert, ArtikelStatus.BEWERTET.value),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Article state changed during briefing preparation.")

    def lade(self, datum: date) -> tuple[str, str, list[BriefingEintrag]] | None:
        row = self._connection.execute(
            "SELECT status, leertext FROM briefing WHERE datum = ?", (datum.isoformat(),)
        ).fetchone()
        if row is None:
            return None
        entries = self._connection.execute(
            "SELECT artikel_id, kategorie, zusammenfassung FROM briefing_eintrag "
            "WHERE datum = ? ORDER BY position", (datum.isoformat(),)
        ).fetchall()
        result = []
        for artikel_id, kategorie, zusammenfassung in entries:
            artikel = self._artikel.lies(ArtikelId(artikel_id))
            if artikel is None:
                raise RuntimeError("Briefing references a missing article.")
            result.append(BriefingEintrag(artikel, kategorie, zusammenfassung))
        return row[0], row[1], result

    def beanspruche(self, datum: date) -> bool:
        with self._connection:
            cursor = self._connection.execute(
                "UPDATE briefing SET status = 'versand_laeuft' WHERE datum = ? AND status = 'bereit'",
                (datum.isoformat(),),
            )
            return cursor.rowcount == 1

    def versendet(self, datum: date, zeitpunkt: datetime) -> None:
        if zeitpunkt.tzinfo is None:
            raise ValueError("Delivery time must be timezone-aware.")
        with self._connection:
            cursor = self._connection.execute(
                "UPDATE briefing SET status = 'versendet', versendet_am = ? "
                "WHERE datum = ? AND status = 'versand_laeuft'",
                (zeitpunkt.astimezone(timezone.utc).isoformat(), datum.isoformat()),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Briefing is not being delivered.")

    def artikel_fuer_datum(self, datum: date) -> list[Artikel]:
        briefing = self.lade(datum)
        if briefing is None or briefing[0] != "versendet":
            return []
        return [eintrag.artikel for eintrag in briefing[2]]

    def bereits_gemeldet(self, artikel: Artikel, zeitpunkt: datetime) -> bool:
        grenze = (zeitpunkt.astimezone(timezone.utc) - timedelta(hours=24)).isoformat()
        return self._connection.execute(
            "SELECT 1 FROM briefing_eintrag e JOIN briefing b ON b.datum = e.datum "
            "WHERE e.artikel_id = ? AND b.status = 'versendet' AND b.versendet_am > ? LIMIT 1",
            (artikel.id.wert, grenze),
        ).fetchone() is not None

    def wiederaufnehmen(self, artikel_id: ArtikelId, zeitpunkt: datetime) -> Artikel | None:
        """Reopen a delivered article after 24 hours if it appears in a feed again."""
        if zeitpunkt.tzinfo is None:
            raise ValueError("Current time must be timezone-aware.")
        grenze = (zeitpunkt.astimezone(timezone.utc) - timedelta(hours=24)).isoformat()
        artikel = self._artikel.lies(artikel_id)
        if artikel is None or artikel.status != ArtikelStatus.IM_BRIEFING:
            return None
        aktualisiert = artikel.wieder_eingegangen()
        with self._connection:
            cursor = self._connection.execute(
                """
                UPDATE artikel SET status = ?, relevanz_score = NULL
                WHERE id = ? AND status = ?
                  AND EXISTS (
                    SELECT 1 FROM briefing_eintrag e JOIN briefing b ON b.datum = e.datum
                    WHERE e.artikel_id = artikel.id AND b.status = 'versendet'
                      AND b.versendet_am <= ?
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM briefing_eintrag e JOIN briefing b ON b.datum = e.datum
                    WHERE e.artikel_id = artikel.id
                      AND (b.status IN ('bereit', 'versand_laeuft')
                           OR (b.status = 'versendet' AND b.versendet_am > ?))
                  )
                """,
                (aktualisiert.status.value, artikel_id.wert,
                 ArtikelStatus.IM_BRIEFING.value, grenze, grenze),
            )
            if cursor.rowcount == 0:
                return None
        return aktualisiert
