"""Feed URL configuration for the seven fixed sources.

URLs verified live against the real endpoints on 2026-11-29 by fetching each
and confirming a valid RSS/XML response.
"""

from __future__ import annotations

from cio_info_agent.domain.artikel.quelle import Quelle

QUELLEN_FEED_URLS: dict[Quelle, str] = {
    Quelle.CIO_COM: "https://www.cio.com/feed/",
    # BSI CERT-Bund security advisories feed (matches the brief's intent:
    # critical security warnings must not be missed).
    Quelle.BSI: "https://wid.cert-bund.de/content/public/securityAdvisory/rss",
    Quelle.HAUFE_IMMOBILIEN: "https://www.haufe.de/xml/rss_129130.xml",
    Quelle.PROPMODO: "https://propmodo.com/feed/",
    Quelle.BITKOM: "https://www.bitkom.org/Presse/Presseinformation/index.xml",
    Quelle.HEISE: "https://www.heise.de/rss/heise-atom.xml",
    Quelle.GOLEM: "https://rss.golem.de/rss.php?feed=RSS2.0",
}
