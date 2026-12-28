"""Daily backups of the SQLite database."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

MAX_SICHERUNGEN = 14
_MUSTER = "cionews-????-??-??.db"


def kopiere_datenbank(quelle: str | Path, ziel: str | Path) -> None:
    """Copy a database that may be in use; `ziel` only appears once it is complete.

    A plain file copy would miss the changes that are still in the WAL file.

    Raises:
        FileNotFoundError: if there is no source file.
        sqlite3.DatabaseError: if the source or the copy is damaged.
    """
    quelle, ziel = Path(quelle), Path(ziel)
    if not quelle.is_file():
        raise FileNotFoundError("The database to copy does not exist.")
    ziel.parent.mkdir(parents=True, exist_ok=True)
    teil = ziel.with_suffix(".tmp")
    teil.unlink(missing_ok=True)
    try:
        # A plain path instead of a URI, because SQLite rejects URIs of network shares.
        with closing(sqlite3.connect(quelle)) as original, closing(sqlite3.connect(teil)) as kopie:
            original.backup(kopie)
            # A single file without WAL companions is easier to keep and restore.
            kopie.execute("PRAGMA journal_mode=DELETE")
            (befund,) = kopie.execute("PRAGMA quick_check(1)").fetchone()
        if befund != "ok":
            raise sqlite3.DatabaseError("The copy of the database is damaged.")
    except sqlite3.Error:
        teil.unlink(missing_ok=True)
        raise
    os.replace(teil, ziel)


def vorhandene_sicherungen(ordner: str | Path) -> list[Path]:
    """Return the backups, oldest first."""
    return sorted(Path(ordner).glob(_MUSTER))


def sichere_einmal_taeglich(db_path: str | Path, ordner: str | Path, heute: date) -> bool:
    """Create the backup of the day if it is missing and drop the oldest ones."""
    ziel = Path(ordner) / f"cionews-{heute.isoformat()}.db"
    if ziel.exists() or not Path(db_path).exists():
        return False
    kopiere_datenbank(db_path, ziel)
    for alte in vorhandene_sicherungen(ordner)[:-MAX_SICHERUNGEN]:
        alte.unlink()
    return True
