"""Whether an article concerns the components that a scanned repository uses."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

_VERSION = re.compile(r"v?(\d+(?:\.\d+)*)")
_GRENZE = re.compile(r"(<=|>=|<|>|=)?\s*v?(\d+(?:\.\d+)*)")
_BEREICH = re.compile(rf"{_GRENZE.pattern}(?:[\s,]+(?:<=|>=|<|>)\s*v?\d+(?:\.\d+)*)*")
_WORTE = (
    (re.compile(r"^(?:before|prior to|earlier than|vor)\s+(?:version\s+)?", re.IGNORECASE), "<"),
    (re.compile(r"^(?:up to|through|bis)\s+(?:version\s+)?", re.IGNORECASE), "<="),
)


class BetroffenheitStufe(str, Enum):
    """The result of the comparison, most serious first.

    There is deliberately no level "not affected": the comparison can only say
    that it found nothing.
    """

    BETROFFEN = "betroffen"
    ZU_PRUEFEN = "zu_pruefen"
    ERWAEHNT = "erwaehnt"
    KEIN_TREFFER = "kein_treffer"
    NICHT_GEPRUEFT = "nicht_geprueft"


@dataclass(frozen=True)
class Betroffenheit:
    stufe: BetroffenheitStufe
    text: str

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("The result of a scan needs a text.")

    def nutzt_komponente(self) -> bool:
        """Return True if a component in use may be concerned, not just a mention."""
        return self.stufe in (BetroffenheitStufe.BETROFFEN, BetroffenheitStufe.ZU_PRUEFEN)


def _als_zahlen(version: str) -> tuple[int, ...] | None:
    treffer = _VERSION.match(version.strip())
    if treffer is None:
        return None
    zahlen = [int(teil) for teil in treffer[1].split(".")]
    while len(zahlen) > 1 and zahlen[-1] == 0:
        zahlen.pop()
    return tuple(zahlen)


def _bedingungen(bereich: str) -> list[tuple[str, tuple[int, ...]]]:
    """Return the conditions of a range, or nothing if it is not fully understood."""
    bereich = bereich.strip()
    for wort, operator in _WORTE:
        bereich = wort.sub(operator, bereich)
    if _BEREICH.fullmatch(bereich) is None:
        return []
    return [(op, _als_zahlen(zahl)) for op, zahl in _GRENZE.findall(bereich)]


def _erfuellt(version: tuple[int, ...], operator: str, grenze: tuple[int, ...]) -> bool:
    return {
        "<": version < grenze, "<=": version <= grenze, ">": version > grenze,
        ">=": version >= grenze, "=": version == grenze, "": version == grenze,
    }[operator]


def bereiche_der_linie(version: str, bereiche: tuple[str, ...]) -> tuple[str, ...]:
    """Return the ranges that name the release line of the version, otherwise all."""
    zahlen = _VERSION.search(version)
    if zahlen is None:
        return bereiche
    linie = zahlen[1].split(".")[0]
    passende = tuple(
        b for b in bereiche if any(zahl.split(".")[0] == linie for _, zahl in _GRENZE.findall(b))
    )
    return passende or bereiche


def ist_verwundbar(version: str, bereiche: tuple[str, ...]) -> bool:
    """Return True if the version certainly lies in one of the affected ranges.

    A range is a list of conditions such as ">=20.0 <20.19.1". Advisories often
    name one upper limit per release line ("<20.19.1", "<22.12.1"); such a limit
    then only counts for its own line and for lines older than all of them.
    """
    zahlen = _als_zahlen(version)
    if zahlen is None:
        return False
    obergrenzen = []
    for bereich in bereiche:
        bedingungen = _bedingungen(bereich)
        # Without an upper limit, a fixed version would count as vulnerable, too.
        if all(op in (">", ">=") for op, _ in bedingungen):
            continue
        # A pre-release is older than the version it is named after.
        if "-" in version and any(grenze == zahlen for _, grenze in bedingungen):
            continue
        if len(bedingungen) == 1 and bedingungen[0][0] in ("<", "<="):
            obergrenzen.append(bedingungen[0])
        elif all(_erfuellt(zahlen, op, grenze) for op, grenze in bedingungen):
            return True
    eigene_linie = [g for g in obergrenzen if g[1][0] == zahlen[0]]
    if len(eigene_linie) == 1:
        return _erfuellt(zahlen, *eigene_linie[0])
    if eigene_linie:
        # Several limits within one line: only below all of them it is certain.
        return all(_erfuellt(zahlen, *g) for g in eigene_linie)
    return bool(obergrenzen) and all(_erfuellt(zahlen, *g) for g in obergrenzen)
