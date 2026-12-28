"""Configure one JSON object per operational log line."""

from __future__ import annotations

import json
import logging
import sys
import traceback
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info and record.exc_info[1] is not None:
            data.update(_beschreibe_exception(record.exc_info[1]))
        return json.dumps(data, ensure_ascii=False)


def _beschreibe_exception(exc: BaseException) -> dict[str, object]:
    """Describe an exception by types and location only.

    Exception messages are left out on purpose: they can contain secrets.
    """
    data: dict[str, object] = {"exception_type": type(exc).__name__}
    kette = [exc]
    while kette[-1].__cause__ is not None and kette[-1].__cause__ not in kette:
        kette.append(kette[-1].__cause__)
    if len(kette) > 1:
        data["exception_causes"] = [type(ursache).__name__ for ursache in kette[1:]]
    stellen = traceback.extract_tb(exc.__traceback__)
    if stellen:
        stelle = stellen[-1]
        data["exception_location"] = f"{Path(stelle.filename).name}:{stelle.lineno} in {stelle.name}"
    return data


_MAX_BYTES_JE_DATEI = 5_000_000
_ALTE_DATEIEN = 5


def configure_logging(datei: Path | None = None) -> None:
    """Log to the console and, if given, to a file of limited size."""
    handler: list[logging.Handler] = []
    # A background process on Windows has no console.
    if sys.stderr is not None:
        handler.append(logging.StreamHandler())
    if datei is not None:
        datei.parent.mkdir(parents=True, exist_ok=True)
        handler.append(RotatingFileHandler(
            datei, maxBytes=_MAX_BYTES_JE_DATEI, backupCount=_ALTE_DATEIEN, encoding="utf-8",
        ))
    root = logging.getLogger()
    root.handlers.clear()
    for ziel in handler:
        ziel.setFormatter(JsonFormatter())
        root.addHandler(ziel)
    root.setLevel(logging.INFO)
    # HTTP client request logs can include URL paths containing bot tokens.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
