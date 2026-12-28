"""Configure one JSON object per operational log line."""

from __future__ import annotations

import json
import logging
import traceback
from datetime import datetime, timezone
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


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    # HTTP client request logs can include URL paths containing bot tokens.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
