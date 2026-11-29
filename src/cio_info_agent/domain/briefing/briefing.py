"""Briefing aggregate; article references are identities, never aggregates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from cio_info_agent.domain.artikel.artikel_id import ArtikelId


class Kategorie(str, Enum):
    REAL_ESTATE_ESG = "Real Estate & ESG"
    ENTERPRISE_IT_CYBER = "Enterprise IT & Cyber"


@dataclass(frozen=True)
class BriefingPosition:
    artikel_id: ArtikelId
    kategorie: Kategorie
    zusammenfassung: str

    def __post_init__(self) -> None:
        if not isinstance(self.kategorie, Kategorie):
            raise ValueError("Invalid briefing category.")
        if not self.zusammenfassung.strip() or len(self.zusammenfassung) > 400:
            raise ValueError("Briefing summary must contain 1 to 400 characters.")


@dataclass(frozen=True)
class Briefing:
    datum: date
    positionen: tuple[BriefingPosition, ...]
    leertext: str

    def __post_init__(self) -> None:
        if len(self.positionen) > 5:
            raise ValueError("A briefing must contain at most five articles.")
        if len({position.artikel_id for position in self.positionen}) != len(self.positionen):
            raise ValueError("A briefing cannot contain duplicate article IDs.")
        if not self.positionen and not self.leertext.strip():
            raise ValueError("An empty briefing must contain an explicit message.")
