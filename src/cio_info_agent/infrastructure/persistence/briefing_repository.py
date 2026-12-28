"""SQLite persistence for atomic briefing preparation and delivery state."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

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
            CREATE TABLE IF NOT EXISTS briefing_warnung (
                datum TEXT NOT NULL REFERENCES briefing(datum),
                position INTEGER NOT NULL,
                artikel_id TEXT NOT NULL REFERENCES artikel(id),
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
        warnungen: tuple[Artikel, ...] = (),
    ) -> bool:
        """Store the briefing atomically; the first one stored for a date wins."""
        briefing = Briefing(
            datum,
            tuple(
                BriefingPosition(e.artikel.id, Kategorie(e.kategorie), e.zusammenfassung)
                for e in eintraege
            ),
            leertext,
            tuple(a.id for a in warnungen),
        )
        with self._connection:
            cursor = self._connection.execute(
                "INSERT INTO briefing (datum, leertext) VALUES (?, ?) ON CONFLICT (datum) DO NOTHING",
                (briefing.datum.isoformat(), briefing.leertext),
            )
            if cursor.rowcount == 0:
                return False
            for position, eintrag in enumerate(eintraege, 1):
                self._transition(eintrag.artikel)
                self._connection.execute(
                    "INSERT INTO briefing_eintrag VALUES (?, ?, ?, ?, ?)",
                    (datum.isoformat(), position, eintrag.artikel.id.wert,
                     eintrag.kategorie, eintrag.zusammenfassung),
                )
            for position, warnung in enumerate(warnungen, 1):
                self._transition(warnung)
                self._connection.execute(
                    "INSERT INTO briefing_warnung VALUES (?, ?, ?)",
                    (datum.isoformat(), position, warnung.id.wert),
                )
            for artikel in nicht_ausgewaehlt:
                self._transition(artikel)
        return True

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

    def warnungen(self, datum: date) -> list[Artikel]:
        """Return the critical warnings of that day's briefing in their order."""
        zeilen = self._connection.execute(
            "SELECT artikel_id FROM briefing_warnung WHERE datum = ? ORDER BY position",
            (datum.isoformat(),),
        ).fetchall()
        artikel = [self._artikel.lies(ArtikelId(artikel_id)) for (artikel_id,) in zeilen]
        if None in artikel:
            raise RuntimeError("Briefing references a missing article.")
        return artikel

    def beanspruche(self, datum: date) -> bool:
        with self._connection:
            cursor = self._connection.execute(
                "UPDATE briefing SET status = 'versand_laeuft' WHERE datum = ? AND status = 'bereit'",
                (datum.isoformat(),),
            )
            return cursor.rowcount == 1

    def freigeben(self, datum: date) -> None:
        """Release a claimed briefing that was certainly not delivered."""
        with self._connection:
            cursor = self._connection.execute(
                "UPDATE briefing SET status = 'bereit' WHERE datum = ? AND status = 'versand_laeuft'",
                (datum.isoformat(),),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Briefing is not being delivered.")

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
        if briefing is None or not _gilt_als_versendet(briefing[0]):
            return []
        return [eintrag.artikel for eintrag in briefing[2]]

    def warnungen_fuer_datum(self, datum: date) -> list[Artikel]:
        briefing = self.lade(datum)
        if briefing is None or not _gilt_als_versendet(briefing[0]):
            return []
        return self.warnungen(datum)


def _gilt_als_versendet(status: str) -> bool:
    # An uncertain delivery may have arrived, so its articles count as sent.
    return status in ("versendet", "versand_laeuft")
