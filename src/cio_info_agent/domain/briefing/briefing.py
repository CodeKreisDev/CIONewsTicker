"""Briefing aggregate; article references are identities, never aggregates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from cio_info_agent.domain.artikel.artikel_id import ArtikelId

MAX_ARTIKEL = 5
MAX_ZUSAMMENFASSUNG_ZEICHEN = 300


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
        if not self.zusammenfassung.strip() or len(self.zusammenfassung) > MAX_ZUSAMMENFASSUNG_ZEICHEN:
            raise ValueError(
                f"Briefing summary must contain 1 to {MAX_ZUSAMMENFASSUNG_ZEICHEN} characters."
            )


@dataclass(frozen=True)
class Briefing:
    datum: date
    positionen: tuple[BriefingPosition, ...]
    leertext: str
    # Critical security warnings and high ones that concern the own system,
    # listed in addition to the articles.
    warnungen: tuple[ArtikelId, ...] = ()

    def __post_init__(self) -> None:
        if len(self.positionen) > MAX_ARTIKEL:
            raise ValueError(f"A briefing must contain at most {MAX_ARTIKEL} articles.")
        ids = [position.artikel_id for position in self.positionen] + list(self.warnungen)
        if len(set(ids)) != len(ids):
            raise ValueError("A briefing cannot contain duplicate article IDs.")
        if not self.positionen and not self.leertext.strip():
            raise ValueError("An empty briefing must contain an explicit message.")
