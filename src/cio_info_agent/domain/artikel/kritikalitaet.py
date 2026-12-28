"""Severity with which the BSI labels its security advisories."""

from __future__ import annotations

import re
from enum import Enum


class Kritikalitaet(str, Enum):
    """The four severity levels, highest first."""

    KRITISCH = "kritisch"
    HOCH = "hoch"
    MITTEL = "mittel"
    NIEDRIG = "niedrig"

    @classmethod
    def aus_titel(cls, titel: str) -> "Kritikalitaet | None":
        """Return the highest severity label in an advisory title, if there is one."""
        labels = {treffer.lower() for treffer in _LABEL.findall(titel)}
        return next((stufe for stufe in cls if stufe.value in labels), None)


_LABEL = re.compile(r"\[(kritisch|hoch|mittel|niedrig)\]", re.IGNORECASE)


def ohne_kritikalitaet(titel: str) -> str:
    """Return the title without its severity labels, unless nothing else is left."""
    return " ".join(_LABEL.sub(" ", titel).split()) or titel
