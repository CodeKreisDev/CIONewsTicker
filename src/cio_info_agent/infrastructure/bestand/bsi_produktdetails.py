"""Affected products and versions from the machine-readable BSI advisories (CSAF)."""

from __future__ import annotations

import logging
import re

import httpx

from cio_info_agent.application.ports.betroffenheit_ports import ProduktdetailsNichtLesbarError
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.quelle import Quelle

LOG = logging.getLogger(__name__)
_KENNUNG = re.compile(r"[?&]name=WID-SEC-(\d{4})-(\d{1,6})(?:&|$)", re.IGNORECASE)
_TIMEOUT_SEKUNDEN = 10
_MAX_BYTES = 5_000_000
_MAX_ZEILEN = 40
_ZU_VIELE_ANFRAGEN = 429


class BsiProduktdetails:
    def lies(self, artikel: Artikel) -> str:
        kennung = _KENNUNG.search(artikel.link)
        if artikel.quelle != Quelle.BSI or kennung is None:
            return ""
        jahr, nummer = kennung.groups()
        url = (
            f"https://wid.cert-bund.de/.well-known/csaf/white/{jahr}/wid-sec-w-{jahr}-{nummer}.json"
        )
        try:
            antwort = httpx.get(url, timeout=_TIMEOUT_SEKUNDEN)
        except httpx.HTTPError as exc:
            raise ProduktdetailsNichtLesbarError(type(exc).__name__) from exc
        if antwort.is_server_error or antwort.status_code == _ZU_VIELE_ANFRAGEN:
            raise ProduktdetailsNichtLesbarError(f"HTTP {antwort.status_code}")
        try:
            antwort.raise_for_status()
            if len(antwort.content) > _MAX_BYTES:
                return ""
            produkte = _produkte(antwort.json()["product_tree"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # The article itself still names the product.
            LOG.warning("No product details for a BSI advisory: %s", type(exc).__name__)
            return ""
        # Advisories also list every distributor; the products of the title come first.
        woerter = {w for w in re.findall(r"[\w.]+", artikel.titel.lower()) if len(w) > 2}
        produkte.sort(key=lambda p: -len(woerter & set(re.findall(r"[\w.]+", p.lower()))))
        return "\n".join(produkte[:_MAX_ZEILEN])


def _produkte(knoten: dict) -> list[str]:
    """Return the full names of all affected products, without the fixed versions."""
    ergebnis = []
    for zweig in knoten.get("branches", []):
        produkt = zweig.get("product")
        if produkt is not None and not str(produkt["product_id"]).endswith("-fixed"):
            ergebnis.append(str(produkt["name"]))
        ergebnis += _produkte(zweig)
    return list(dict.fromkeys(ergebnis))
