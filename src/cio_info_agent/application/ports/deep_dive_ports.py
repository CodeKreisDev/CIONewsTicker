"""Ports for the Deep-Dive use case (FR8/FR9).

The application layer depends only on these Protocols (AD-6). Concrete
adapters (HTTP article source, LLM provider, persistence) live in
infrastructure. Recognised failures are expressed as the exception types
below so the service can turn them into user-facing German answers.
"""

from __future__ import annotations

from datetime import date
from typing import Protocol

from cio_info_agent.domain.artikel.artikel import Artikel


class ArtikelQuelleError(RuntimeError):
    """Base class for every recognised failure while loading an article source."""


class QuelleNichtGefundenError(ArtikelQuelleError):
    """The article no longer exists at its link (HTTP 404/410)."""


class QuelleNichtErreichbarError(ArtikelQuelleError):
    """The source could not be reached (DNS, connection, TLS or HTTP 5xx failure)."""


class QuelleZeitueberschreitungError(ArtikelQuelleError):
    """The source did not answer within the configured timeout."""


class QuellePaywallError(ArtikelQuelleError):
    """The article is behind a recognisable paywall; it is never bypassed."""


class QuelleZugriffVerweigertError(ArtikelQuelleError):
    """The source refused access (e.g. HTTP 401/403) or demands consent first."""


class QuelleNichtErlaubtError(ArtikelQuelleError):
    """The link (or a redirect target) is not an allowed public http(s) address."""


class QuelleNichtLesbarError(ArtikelQuelleError):
    """The source answered, but not with usable, size-limited HTML article text."""


class VersendeteArtikelRepositoryPort(Protocol):
    """Read access to the Artikel that were actually sent in a briefing."""

    def artikel_fuer_datum(self, datum: date) -> list[Artikel]:
        """Return only the sent Artikel of that day's briefing, in briefing order."""
        ...

    def warnungen_fuer_datum(self, datum: date) -> list[Artikel]:
        """Return the critical BSI warnings sent with that day's briefing."""
        ...


class ArtikelQuellePort(Protocol):
    """Loads the readable text of a public article."""

    def lade(self, link: str) -> str:
        """Return the article's plain text.

        Raises:
            ArtikelQuelleError: one of its subclasses for a recognised failure.
        """
        ...
