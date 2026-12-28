"""ArtikelQuellePort implementation: safely loads public HTML articles over HTTP(S).

Safety properties (SSRF hardening):
- only http/https, only default ports 80/443, no credentials in the URL;
- every hostname is resolved and *all* resolved addresses must be global
  (no private, loopback, link-local, shared, reserved or multicast ranges);
- the TCP connection is pinned to the validated IP, so a second DNS answer
  cannot redirect the request elsewhere (DNS rebinding); TLS still verifies
  the original hostname;
- redirects are followed manually, each target is re-validated, an
  https -> http downgrade is rejected, and the number of hops is limited;
- one overall deadline covers connect, redirects and body download;
- response size is capped (Content-Length and while streaming), compressed
  bodies are refused, and only HTML content types are accepted.

Paywalls are never bypassed: no cookies, no crawler user agents, no archive
services. A recognisable paywall is reported as QuellePaywallError. Consent
pages are not bypassed either: a redirect to one is reported as
QuelleZugriffVerweigertError without loading it.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from cio_info_agent.application.ports.deep_dive_ports import (
    QuelleNichtErlaubtError,
    QuelleNichtErreichbarError,
    QuelleNichtGefundenError,
    QuelleNichtLesbarError,
    QuellePaywallError,
    QuelleZeitueberschreitungError,
    QuelleZugriffVerweigertError,
)

Resolver = Callable[[str, int], list[str]]
"""(host, port) -> list of IP address strings."""

Verbinder = Callable[[str, str, int, str, float], http.client.HTTPConnection]
"""(scheme, host, port, pinned_ip, timeout) -> unopened HTTP(S) connection."""

_ERLAUBTE_PORTS = {"http": 80, "https": 443}
_WEITERLEITUNGS_STATUS = {301, 302, 303, 307, 308}
_HTML_TYPEN = {"text/html", "application/xhtml+xml"}
_LESE_BLOCK_BYTES = 64 * 1024
_KURZER_TEXT_ZEICHEN = 1500
_ZUSTIMMUNGS_PFADE = ("/zustimmung/", "/consent")
# IPv4-compatible and NAT64 addresses embed an IPv4 address that may be internal.
_IPV6_MIT_EINGEBETTETER_IPV4 = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("64:ff9b::/96"),
)

_STANDARD_USER_AGENT = "CIOInfoAgent/0.1 (+deep-dive; respects paywalls)"

_STARKES_PAYWALL_SIGNAL = re.compile(
    r"""(["']?isAccessibleForFree["']?\s*[:=]\s*["']?false)"""
    r"""|(itemprop\s*=\s*["']isAccessibleForFree["'][^>]*content\s*=\s*["']false)"""
    r"""|(content\s*=\s*["']false["'][^>]*itemprop\s*=\s*["']isAccessibleForFree)""",
    re.IGNORECASE,
)
_SCHWACHES_PAYWALL_MARKUP = re.compile(
    r"""(class|id)\s*=\s*["'][^"']*\b(paywall|paywalled|piano-paywall|regwall)\b""",
    re.IGNORECASE,
)
_PAYWALL_PHRASEN = (
    "jetzt abonnieren",
    "um weiterzulesen",
    "weiterlesen mit",
    "exklusiv für abonnenten",
    "nur für abonnenten",
    "abo abschließen",
    "subscribe to continue",
    "subscribe to read",
    "subscribers only",
    "this content is for subscribers",
)

_UEBERSPRUNGENE_TAGS = {
    "script", "style", "noscript", "template", "svg", "nav", "header",
    "footer", "aside", "button", "iframe", "select",
}
_BLOCK_TAGS = {
    "p", "div", "section", "article", "main", "br", "li", "ul", "ol",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "tr", "table",
    "figcaption", "dd", "dt",
}


def _standard_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _standard_verbinder_fabrik(ssl_context: ssl.SSLContext) -> Verbinder:
    def verbinde(
        scheme: str, host: str, port: int, ip: str, timeout: float
    ) -> http.client.HTTPConnection:
        if scheme == "https":
            verbindung: http.client.HTTPConnection = http.client.HTTPSConnection(
                host, port, timeout=timeout, context=ssl_context
            )
        else:
            verbindung = http.client.HTTPConnection(host, port, timeout=timeout)

        def pinned_create_connection(
            adresse: tuple[str, int], timeout: float | None = None, source_address=None
        ) -> socket.socket:
            return socket.create_connection((ip, adresse[1]), timeout, source_address)

        # Pins the TCP target to the validated IP; Host header and TLS SNI /
        # certificate verification keep using the original hostname.
        verbindung._create_connection = pinned_create_connection  # type: ignore[attr-defined]
        return verbindung

    return verbinde


def _ist_oeffentliche_adresse(ip_text: str) -> bool:
    try:
        adresse = ipaddress.ip_address(ip_text.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(adresse, ipaddress.IPv6Address) and adresse.ipv4_mapped is not None:
        adresse = adresse.ipv4_mapped
    if isinstance(adresse, ipaddress.IPv6Address) and (
        adresse.is_site_local or any(adresse in netz for netz in _IPV6_MIT_EINGEBETTETER_IPV4)
    ):
        return False
    return adresse.is_global and not adresse.is_multicast


class _ArtikelTextParser(HTMLParser):
    """Extracts readable text, preferring the content of <article> if present."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ueberspringen = 0
        self._artikel_tiefe = 0
        self.alle_teile: list[str] = []
        self.artikel_teile: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _UEBERSPRUNGENE_TAGS:
            self._ueberspringen += 1
        elif tag == "article":
            self._artikel_tiefe += 1
        if tag in _BLOCK_TAGS:
            self._anhaengen("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag in _BLOCK_TAGS:
            self._anhaengen("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _UEBERSPRUNGENE_TAGS:
            if self._ueberspringen > 0:
                self._ueberspringen -= 1
        elif tag == "article" and self._artikel_tiefe > 0:
            self._artikel_tiefe -= 1
        if tag in _BLOCK_TAGS:
            self._anhaengen("\n")

    def handle_data(self, data: str) -> None:
        if self._ueberspringen == 0:
            self._anhaengen(data)

    def _anhaengen(self, text: str) -> None:
        self.alle_teile.append(text)
        if self._artikel_tiefe > 0:
            self.artikel_teile.append(text)


def _normalisiere(teile: list[str]) -> str:
    zeilen = (" ".join(zeile.split()) for zeile in "".join(teile).splitlines())
    return "\n".join(zeile for zeile in zeilen if zeile)


def extrahiere_text(html: str) -> str:
    """Return the readable plain text of an HTML document."""
    parser = _ArtikelTextParser()
    parser.feed(html)
    parser.close()
    artikel_text = _normalisiere(parser.artikel_teile)
    return artikel_text if artikel_text else _normalisiere(parser.alle_teile)


def ist_paywall(html: str, text: str) -> bool:
    """Heuristically detect a recognisable paywall (never used to bypass one)."""
    if _STARKES_PAYWALL_SIGNAL.search(html):
        return True
    if len(text) >= _KURZER_TEXT_ZEICHEN:
        return False
    text_klein = text.casefold()
    return bool(_SCHWACHES_PAYWALL_MARKUP.search(html)) or any(
        phrase in text_klein for phrase in _PAYWALL_PHRASEN
    )


class HttpArtikelQuelle:
    """Loads the plain text of a public HTML article with strict safety limits."""

    def __init__(
        self,
        *,
        timeout_sekunden: float = 10.0,
        max_bytes: int = 8_000_000,
        max_weiterleitungen: int = 5,
        max_text_zeichen: int = 20_000,
        min_text_zeichen: int = 200,
        user_agent: str = _STANDARD_USER_AGENT,
        resolver: Resolver | None = None,
        verbinder: Verbinder | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if timeout_sekunden <= 0 or max_bytes <= 0 or max_weiterleitungen < 0 or max_text_zeichen <= 0:
            raise ValueError("Timeout, Größen- und Weiterleitungslimits müssen positiv sein.")
        if min_text_zeichen < 0:
            raise ValueError("Die Mindestlänge des Textes darf nicht negativ sein.")
        self._timeout = timeout_sekunden
        self._max_bytes = max_bytes
        self._max_weiterleitungen = max_weiterleitungen
        self._max_text_zeichen = max_text_zeichen
        self._min_text_zeichen = min_text_zeichen
        self._user_agent = user_agent
        self._resolver = resolver or _standard_resolver
        self._verbinder = verbinder or _standard_verbinder_fabrik(
            ssl_context or ssl.create_default_context()
        )

    def lade(self, link: str) -> str:
        frist = time.monotonic() + self._timeout
        url = link
        vorheriges_schema: str | None = None

        for _ in range(self._max_weiterleitungen + 1):
            schema, host, port, pfad = self._pruefe_url(url)
            if vorheriges_schema == "https" and schema != "https":
                raise QuelleNichtErlaubtError("Weiterleitung von https auf http ist nicht erlaubt.")
            # A path the briefing link itself contains is an article about the topic.
            ziel_pfad = pfad.split("?", 1)[0].lower()
            if any(teil in ziel_pfad and teil not in link.lower() for teil in _ZUSTIMMUNGS_PFADE):
                raise QuelleZugriffVerweigertError("Die Quelle verlangt zuerst eine Zustimmung.")
            ip = self._sichere_ip(host, port)

            verbindung = self._verbinder(schema, host, port, ip, self._restzeit(frist))
            try:
                try:
                    verbindung.request(
                        "GET",
                        pfad,
                        headers={
                            "User-Agent": self._user_agent,
                            "Accept": "text/html,application/xhtml+xml;q=0.9",
                            "Accept-Encoding": "identity",
                            "Connection": "close",
                        },
                    )
                    if verbindung.sock is not None:
                        verbindung.sock.settimeout(self._restzeit(frist))
                    antwort = verbindung.getresponse()
                    status = antwort.status

                    if status in _WEITERLEITUNGS_STATUS:
                        ziel = antwort.getheader("Location")
                        if not ziel:
                            raise QuelleNichtLesbarError("Weiterleitung ohne Ziel.")
                        try:
                            url = urljoin(url, ziel.strip())
                        except ValueError as fehler:
                            raise QuelleNichtErlaubtError("Weiterleitungsziel ist ungültig.") from fehler
                        vorheriges_schema = schema
                        continue

                    self._pruefe_status(status)
                    html = self._lies_html(antwort, frist)
                except (socket.timeout, TimeoutError) as fehler:
                    raise QuelleZeitueberschreitungError("Zeitüberschreitung beim Abruf.") from fehler
                except ssl.SSLError as fehler:
                    raise QuelleNichtErreichbarError("TLS-Fehler beim Abruf.") from fehler
                except (http.client.HTTPException, OSError) as fehler:
                    raise QuelleNichtErreichbarError(f"Verbindungsfehler: {fehler}") from fehler
            finally:
                verbindung.close()

            text = extrahiere_text(html)
            if ist_paywall(html, text):
                raise QuellePaywallError("Artikel liegt hinter einer Bezahlschranke.")
            # Pages that build their content with JavaScript only yield a few words.
            if not text or len(text) < self._min_text_zeichen:
                raise QuelleNichtLesbarError("Kein ausreichender lesbarer Text gefunden.")
            return text[: self._max_text_zeichen]

        raise QuelleNichtLesbarError("Zu viele Weiterleitungen.")

    @staticmethod
    def _pruefe_url(url: str) -> tuple[str, str, int, str]:
        if any(zeichen in url for zeichen in ("\r", "\n", "\t", " ", "\\")):
            raise QuelleNichtErlaubtError("URL enthält unzulässige Zeichen.")
        try:
            teile = urlsplit(url)
            port = teile.port
        except ValueError as fehler:
            raise QuelleNichtErlaubtError("URL ist ungültig.") from fehler
        schema = teile.scheme.lower()
        if schema not in _ERLAUBTE_PORTS:
            raise QuelleNichtErlaubtError("Nur http- und https-Links sind erlaubt.")
        if teile.username is not None or teile.password is not None:
            raise QuelleNichtErlaubtError("Zugangsdaten in URLs sind nicht erlaubt.")
        host = teile.hostname
        if not host:
            raise QuelleNichtErlaubtError("URL ohne Host.")
        standard_port = _ERLAUBTE_PORTS[schema]
        if port is not None and port != standard_port:
            raise QuelleNichtErlaubtError("Nur Standard-Ports sind erlaubt.")
        pfad = quote(teile.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if teile.query:
            pfad += "?" + quote(teile.query, safe="/%:@!$&'()*+,;=-._~?")
        return schema, host, standard_port, pfad

    def _sichere_ip(self, host: str, port: int) -> str:
        try:
            adressen = self._resolver(host, port)
        except (OSError, UnicodeError) as fehler:
            raise QuelleNichtErreichbarError("Host konnte nicht aufgelöst werden.") from fehler
        if not adressen:
            raise QuelleNichtErreichbarError("Host konnte nicht aufgelöst werden.")
        if not all(_ist_oeffentliche_adresse(adresse) for adresse in adressen):
            raise QuelleNichtErlaubtError("Private oder lokale Adressen sind nicht erlaubt.")
        return adressen[0]

    @staticmethod
    def _pruefe_status(status: int) -> None:
        if status == 200:
            return
        if status in (404, 410):
            raise QuelleNichtGefundenError(f"HTTP {status}")
        if status == 402:
            raise QuellePaywallError("HTTP 402")
        if status in (401, 403, 451):
            raise QuelleZugriffVerweigertError(f"HTTP {status}")
        if status in (408, 504):
            raise QuelleZeitueberschreitungError(f"HTTP {status}")
        if status >= 500:
            raise QuelleNichtErreichbarError(f"HTTP {status}")
        raise QuelleNichtLesbarError(f"HTTP {status}")

    def _lies_html(self, antwort: http.client.HTTPResponse, frist: float) -> str:
        inhaltstyp = antwort.getheader("Content-Type") or ""
        medientyp = inhaltstyp.split(";", 1)[0].strip().lower()
        if medientyp and medientyp not in _HTML_TYPEN:
            raise QuelleNichtLesbarError(f"Kein HTML-Inhalt ({medientyp}).")
        kodierung = (antwort.getheader("Content-Encoding") or "identity").strip().lower()
        if kodierung not in ("", "identity"):
            raise QuelleNichtLesbarError("Komprimierte Antworten werden nicht verarbeitet.")
        laenge = antwort.getheader("Content-Length")
        if laenge is not None:
            try:
                if int(laenge) > self._max_bytes:
                    raise QuelleNichtLesbarError("Artikel überschreitet das Größenlimit.")
            except ValueError as fehler:
                raise QuelleNichtLesbarError("Ungültige Content-Length.") from fehler

        daten = bytearray()
        while True:
            self._restzeit(frist)
            # read1 performs at most one socket read (bounded by the socket
            # timeout), so a slowly dripping server cannot stretch the
            # overall deadline by more than one socket timeout.
            block = antwort.read1(min(_LESE_BLOCK_BYTES, self._max_bytes + 1 - len(daten)))
            if not block:
                break
            daten.extend(block)
            if len(daten) > self._max_bytes:
                raise QuelleNichtLesbarError("Artikel überschreitet das Größenlimit.")

        zeichensatz = self._zeichensatz(inhaltstyp)
        try:
            return daten.decode(zeichensatz, errors="replace")
        except LookupError:
            return daten.decode("utf-8", errors="replace")

    @staticmethod
    def _zeichensatz(inhaltstyp: str) -> str:
        treffer = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", inhaltstyp, re.IGNORECASE)
        return treffer.group(1) if treffer else "utf-8"

    @staticmethod
    def _restzeit(frist: float) -> float:
        rest = frist - time.monotonic()
        if rest <= 0:
            raise QuelleZeitueberschreitungError("Zeitüberschreitung beim Abruf.")
        return rest
