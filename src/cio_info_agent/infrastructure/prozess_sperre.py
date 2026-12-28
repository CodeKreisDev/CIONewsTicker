"""Make sure that every process of the application runs only once per database."""

from __future__ import annotations

import sqlite3
from pathlib import Path


class ProzessLaeuftBereitsError(RuntimeError):
    """Another instance of the process holds the lock."""


class ProzessSperre:
    """A lock that the operating system releases even after a crash.

    An exclusive SQLite transaction on a file of its own works the same way on
    every platform and, unlike a PID file, never outlives its process.
    """

    def __init__(self, db_path: str | Path, prozess: str, wartezeit: float = 0) -> None:
        self._pfad = Path(db_path).with_name(f"{prozess}-sperre.db")
        self._wartezeit = wartezeit
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> "ProzessSperre":
        self._pfad.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._pfad, timeout=self._wartezeit, isolation_level=None)
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            connection.close()
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            raise ProzessLaeuftBereitsError(f"{self._pfad.name} is locked.") from exc
        self._connection = connection
        return self

    def __exit__(self, *args: object) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None


def laeuft(db_path: str | Path, prozess: str) -> bool:
    """Return True if an instance of the process is running."""
    try:
        with ProzessSperre(db_path, prozess):
            return False
    except ProzessLaeuftBereitsError:
        return True
