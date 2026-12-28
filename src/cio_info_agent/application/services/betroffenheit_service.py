"""Compare the articles of a briefing with the components of a repository.

The LLM only reads the public article and names the affected products. The
comparison itself runs locally, so nothing about the repository leaves the host.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from cio_info_agent.application.ports.betroffenheit_ports import (
    Bestand,
    Bestandteil,
    BestandNichtLesbarError,
    ProduktdetailsPort,
    Produkt,
    RepositoryBestandPort,
    RepositoryQuellePort,
)
from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
    LLMPort,
)
from cio_info_agent.application.services.briefing_format import begrenze_utf16
from cio_info_agent.application.services.scoring_service import MAX_AUSFAELLE_IN_FOLGE
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_id import ArtikelId
from cio_info_agent.domain.betroffenheit.betroffenheit import (
    Betroffenheit,
    BetroffenheitStufe,
    bereiche_der_linie,
    ist_verwundbar,
)

LOG = logging.getLogger(__name__)
_MAX_ZEICHEN = 140
# "@1.2.3" of a package or action, ":1.2" or "@sha256:..." of an image.
_VERSIONSANGABE = re.compile(r"(?<=.)[@:].*$")


class BetroffenheitService:
    def __init__(
        self, quelle: RepositoryQuellePort, llm: LLMPort, details: ProduktdetailsPort,
    ) -> None:
        self._quelle = quelle
        self._llm = llm
        self._details = details

    def pruefe(self, artikel: Sequence[Artikel]) -> dict[ArtikelId, Betroffenheit]:
        """Return one result per article; no failure may prevent the briefing."""
        ergebnisse = {
            a.id: Betroffenheit(
                BetroffenheitStufe.NICHT_GEPRUEFT, f"{self._quelle.name}: nicht geprüft",
            ) for a in artikel
        }
        if not artikel:
            return ergebnisse
        try:
            with self._quelle as repository:
                bestand = repository.bestand()
                ausfaelle_in_folge = 0
                for a in artikel:
                    if ausfaelle_in_folge == MAX_AUSFAELLE_IN_FOLGE:
                        LOG.error("LLM is unavailable; the repository scan stopped early")
                        break
                    try:
                        produkte = self._llm.nenne_betroffene_produkte(
                            a.titel, a.beschreibung, self._details.lies(a),
                        )
                        ergebnisse[a.id] = self._vergleiche(produkte, bestand, repository)
                    except (LLMNichtErreichbarError, LLMAntwortUngueltigError) as fehler:
                        LOG.warning("Article not scanned: %s", type(fehler).__name__)
                        nicht_erreichbar = isinstance(fehler, LLMNichtErreichbarError)
                        ausfaelle_in_folge = ausfaelle_in_folge + 1 if nicht_erreichbar else 0
                        continue
                    except Exception:
                        LOG.exception("Article not scanned because of an unexpected error")
                    ausfaelle_in_folge = 0
        except BestandNichtLesbarError as fehler:
            LOG.error("The repository could not be scanned: %s", fehler)
        except Exception:
            LOG.exception("The repository scan ended with an unexpected error")
        return ergebnisse

    def _vergleiche(
        self, produkte: Sequence[Produkt], bestand: Bestand, repository: RepositoryBestandPort,
    ) -> Betroffenheit:
        name = self._quelle.name
        pruefen: list[str] = []
        for produkt in produkte:
            eigene = [
                *_finde(produkt.npm, bestand.npm),
                *_finde([n.rpartition("/")[2] for n in produkt.docker], bestand.docker),
                *_finde(["/".join(n.split("/")[:2]) for n in produkt.actions], bestand.actions),
            ]
            for teil in eigene:
                if teil.exakt and ist_verwundbar(teil.version, produkt.bereiche):
                    return _ergebnis(
                        BetroffenheitStufe.BETROFFEN,
                        f"{name} betroffen: {teil.name} {teil.version}"
                        + _verwundbar(teil, produkt),
                    )
            pruefen += [f"{teil.name} {teil.version}".strip() + _verwundbar(teil, produkt) for teil in eigene]
            pruefen += [
                f"{teil.name} {teil.version}".strip() for teil in _finde(produkt.clients, bestand.npm)
            ]
        if pruefen:
            return _ergebnis(
                BetroffenheitStufe.ZU_PRUEFEN,
                f"{name} prüfen: nutzt {', '.join(dict.fromkeys(pruefen))}",
            )
        for produkt in produkte:
            anzahl = repository.zaehle_erwaehnungen(produkt.name)
            if anzahl:
                dateien = "1 Datei" if anzahl == 1 else f"{anzahl} Dateien"
                return _ergebnis(
                    BetroffenheitStufe.ERWAEHNT,
                    f"{name}: im Code erwähnt ({begrenze_utf16(produkt.name, 40)}, {dateien})",
                )
        return _ergebnis(BetroffenheitStufe.KEIN_TREFFER, f"{name}: kein Treffer")


def _ergebnis(stufe: BetroffenheitStufe, text: str) -> Betroffenheit:
    return Betroffenheit(stufe, begrenze_utf16(" ".join(text.split()), _MAX_ZEICHEN))


def _verwundbar(teil: Bestandteil, produkt: Produkt) -> str:
    bereiche = bereiche_der_linie(teil.version, produkt.bereiche)
    return f" (verwundbar: {', '.join(bereiche)})" if bereiche else ""


def _finde(namen: Sequence[str], teile: Sequence[Bestandteil]) -> list[Bestandteil]:
    gesucht = {_VERSIONSANGABE.sub("", name.strip().lower()) for name in namen}
    return [teil for teil in teile if teil.name.lower() in gesucht]
