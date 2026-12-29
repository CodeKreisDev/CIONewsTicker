"""Compare the articles of a briefing with the components of a repository.

The LLM only reads the public article and names the affected products. The
comparison itself runs locally, so nothing about the repository leaves the host.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from cio_info_agent.application.ports.betroffenheit_ports import (
    Bestand,
    Bestandteil,
    BestandNichtLesbarError,
    ProduktdetailsNichtLesbarError,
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
# On some days a hundred advisories are compared; one after the other takes minutes.
_GLEICHZEITIGE_ANFRAGEN = 5
# Two groups: a short overload hits all simultaneous requests and is no outage.
_MAX_AUSFAELLE_IN_FOLGE = 2 * _GLEICHZEITIGE_ANFRAGEN
# The delivery waits for the preparation, so the scan must not take all the time.
_MAX_DAUER_SEKUNDEN = 10 * 60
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
        nicht_geprueft = Betroffenheit(
            BetroffenheitStufe.NICHT_GEPRUEFT, f"{self._quelle.name}: nicht geprüft",
        )
        ergebnisse = {a.id: nicht_geprueft for a in artikel}
        try:
            for a, ergebnis in self.pruefe_einzeln(artikel):
                ergebnisse[a.id] = ergebnis
        except LLMNichtErreichbarError:
            LOG.error("No article was scanned, because the LLM is unreachable")
        return ergebnisse

    def pruefe_einzeln(
        self, artikel: Sequence[Artikel],
    ) -> Iterator[tuple[Artikel, Betroffenheit]]:
        """Yield the result of every article that could be compared, as soon as it is known.

        Articles without a result are left out.

        Raises:
            LLMNichtErreichbarError: at the end, if the LLM answered no request at all.
        """
        if not artikel:
            return
        ende = monotonic() + _MAX_DAUER_SEKUNDEN
        try:
            with (
                self._quelle as repository,
                ThreadPoolExecutor(_GLEICHZEITIGE_ANFRAGEN) as anfragen,
            ):
                bestand = repository.bestand()
                ausfaelle_in_folge = 0
                llm_hat_geantwortet = False
                for start in range(0, len(artikel), _GLEICHZEITIGE_ANFRAGEN):
                    if ausfaelle_in_folge >= _MAX_AUSFAELLE_IN_FOLGE:
                        LOG.error("LLM is unavailable; the repository scan stopped early")
                        break
                    if monotonic() > ende:
                        LOG.error("The repository scan takes too long and stopped early")
                        break
                    gruppe = artikel[start:start + _GLEICHZEITIGE_ANFRAGEN]
                    antworten = [anfragen.submit(self._nenne_produkte, a) for a in gruppe]
                    for a, antwort in zip(gruppe, antworten, strict=True):
                        ergebnis = None
                        try:
                            produkte, vollstaendig = antwort.result()
                            ergebnis = self._vergleiche(produkte, bestand, repository)
                        except LLMNichtErreichbarError:
                            LOG.warning("Article not scanned: the LLM is unreachable")
                            ausfaelle_in_folge += 1
                            continue
                        except LLMAntwortUngueltigError:
                            LOG.warning("Article not scanned: unusable answer of the LLM")
                        except Exception:
                            LOG.exception("Article not scanned because of an unexpected error")
                        ausfaelle_in_folge = 0
                        llm_hat_geantwortet = True
                        # Without the details, only a match is certain.
                        if ergebnis and (vollstaendig or ergebnis.nutzt_komponente()):
                            yield a, ergebnis
                if not llm_hat_geantwortet:
                    raise LLMNichtErreichbarError("No answer during the repository scan.")
        except LLMNichtErreichbarError:
            raise
        except BestandNichtLesbarError as fehler:
            LOG.error("The repository could not be scanned: %s", fehler)
        except Exception:
            LOG.exception("The repository scan ended with an unexpected error")

    def _nenne_produkte(self, artikel: Artikel) -> tuple[list[Produkt], bool]:
        """Return the affected products and whether all published details were available."""
        try:
            details, vollstaendig = self._details.lies(artikel), True
        except ProduktdetailsNichtLesbarError as fehler:
            LOG.warning("Product details are unavailable: %s", fehler)
            details, vollstaendig = "", False
        produkte = self._llm.nenne_betroffene_produkte(
            artikel.titel, artikel.beschreibung, details,
        )
        return produkte, vollstaendig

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
