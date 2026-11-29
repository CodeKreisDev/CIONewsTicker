"""Isolated tests for HttpArtikelQuelle.

No real network access: a local HTTP server is used, and an injected
resolver maps fictitious hostnames to (public or private) IPs. The injected
connector always connects to the local test server.
"""

from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from cio_info_agent.application.ports.deep_dive_ports import (
    QuelleNichtErlaubtError,
    QuelleNichtGefundenError,
    QuelleNichtLesbarError,
    QuellePaywallError,
    QuelleZeitueberschreitungError,
    QuelleZugriffVerweigertError,
)
from cio_info_agent.infrastructure.web.http_artikel_quelle import (
    HttpArtikelQuelle,
    _standard_verbinder_fabrik,
    extrahiere_text,
    ist_paywall,
)

_OEFFENTLICHE_IP = "93.184.216.34"
_ARTIKEL_HTML = (
    "<html><head><title>T</title><script>var x = 'geheim';</script></head><body>"
    "<nav>Menü</nav><article><h1>Überschrift</h1><p>Erster Absatz &amp; mehr.</p>"
    "<aside>Werbung</aside><p>Zweiter Absatz.</p></article><footer>Impressum</footer>"
    "</body></html>"
)
_PAYWALL_HTML = (
    '<html><head><script type="application/ld+json">{"isAccessibleForFree": false}</script>'
    "</head><body><article><p>Anreißer.</p></article></body></html>"
)

_ROUTEN: dict[str, tuple[int, dict[str, str], bytes]] = {
    "/artikel": (200, {"Content-Type": "text/html; charset=utf-8"}, _ARTIKEL_HTML.encode()),
    "/latin1": (200, {"Content-Type": "text/html; charset=iso-8859-1"}, "<p>Grüße</p>".encode("latin-1")),
    "/paywall": (200, {"Content-Type": "text/html"}, _PAYWALL_HTML.encode()),
    "/402": (402, {"Content-Type": "text/html"}, b"pay"),
    "/403": (403, {"Content-Type": "text/html"}, b"no"),
    "/404": (404, {"Content-Type": "text/html"}, b"weg"),
    "/410": (410, {"Content-Type": "text/html"}, b"weg"),
    "/500": (500, {"Content-Type": "text/html"}, b"kaputt"),
    "/pdf": (200, {"Content-Type": "application/pdf"}, b"%PDF"),
    "/gzip": (200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, b"\x1f\x8b"),
    "/leer": (200, {"Content-Type": "text/html"}, b"<html><script>x</script></html>"),
    "/gross": (200, {"Content-Type": "text/html"}, b"<p>" + b"a" * 5000 + b"</p>"),
    "/weiter-oeffentlich": (302, {"Location": "http://public.example/artikel"}, b""),
    "/weiter-relativ": (301, {"Location": "/artikel"}, b""),
    "/weiter-privat": (302, {"Location": "http://intern.example/artikel"}, b""),
    "/weiter-loopback": (307, {"Location": "http://127.0.0.1/artikel"}, b""),
    "/weiter-schema": (302, {"Location": "file:///etc/passwd"}, b""),
    "/weiter-http": (302, {"Location": "http://public.example/artikel"}, b""),
    "/weiter-schleife": (302, {"Location": "/weiter-schleife"}, b""),
    "/weiter-ohne-ziel": (302, {}, b""),
}


class _Handler(BaseHTTPRequestHandler):
    empfangene_hosts: list[str] = []

    def do_GET(self) -> None:  # noqa: N802
        _Handler.empfangene_hosts.append(self.headers.get("Host", ""))
        pfad = self.path.split("?", 1)[0]
        if pfad == "/langsam":
            time.sleep(1.5)
            self._sende(200, {"Content-Type": "text/html"}, b"<p>spaet</p>")
            return
        if pfad == "/tropfen":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"<p>x</p>")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            return
        status, header, koerper = _ROUTEN.get(pfad, (404, {}, b""))
        self._sende(status, header, koerper)

    def _sende(self, status: int, header: dict[str, str], koerper: bytes) -> None:
        self.send_response(status)
        for name, wert in header.items():
            self.send_header(name, wert)
        self.send_header("Content-Length", str(len(koerper)))
        self.end_headers()
        self.wfile.write(koerper)

    def log_message(self, *args) -> None:
        pass


class _LeiserServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # Clients aborting on purpose (timeout/size tests) are expected here.
        pass


@pytest.fixture(scope="module")
def server_port() -> Iterator[int]:
    server = _LeiserServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


_DNS = {
    "public.example": [_OEFFENTLICHE_IP],
    "secure.example": [_OEFFENTLICHE_IP],
    "intern.example": ["10.0.0.5"],
    "gemischt.example": [_OEFFENTLICHE_IP, "192.168.1.10"],
    "v6lokal.example": ["::1"],
    "v6mapped.example": ["::ffff:127.0.0.1"],
    "metadata.example": ["169.254.169.254"],
    "cgnat.example": ["100.64.0.1"],
    "127.0.0.1": ["127.0.0.1"],
}


def _resolver(host: str, port: int) -> list[str]:
    if host not in _DNS:
        raise OSError("unbekannter Host")
    return _DNS[host]


def _quelle(server_port: int, verbindungen: list[tuple[str, str, int, str]] | None = None, **kwargs) -> HttpArtikelQuelle:
    def verbinder(schema: str, host: str, port: int, ip: str, timeout: float) -> http.client.HTTPConnection:
        if verbindungen is not None:
            verbindungen.append((schema, host, port, ip))
        return http.client.HTTPConnection("127.0.0.1", server_port, timeout=timeout)

    kwargs.setdefault("timeout_sekunden", 5.0)
    return HttpArtikelQuelle(resolver=_resolver, verbinder=verbinder, **kwargs)


def test_laedt_artikeltext_ohne_navigation_und_skripte(server_port: int) -> None:
    verbindungen: list[tuple[str, str, int, str]] = []

    text = _quelle(server_port, verbindungen).lade("http://public.example/artikel")

    assert text == "Überschrift\nErster Absatz & mehr.\nZweiter Absatz."
    assert verbindungen == [("http", "public.example", 80, _OEFFENTLICHE_IP)]


def test_beachtet_zeichensatz(server_port: int) -> None:
    assert _quelle(server_port).lade("http://public.example/latin1") == "Grüße"


def test_kuerzt_text_auf_maximum(server_port: int) -> None:
    assert _quelle(server_port, max_text_zeichen=5).lade("http://public.example/artikel") == "Übers"


@pytest.mark.parametrize(
    ("pfad", "fehler_typ"),
    [
        ("/404", QuelleNichtGefundenError),
        ("/410", QuelleNichtGefundenError),
        ("/402", QuellePaywallError),
        ("/paywall", QuellePaywallError),
        ("/403", QuelleZugriffVerweigertError),
        ("/500", QuelleNichtLesbarError),
        ("/pdf", QuelleNichtLesbarError),
        ("/gzip", QuelleNichtLesbarError),
        ("/leer", QuelleNichtLesbarError),
    ],
)
def test_http_fehler_werden_klassifiziert(server_port: int, pfad: str, fehler_typ: type[Exception]) -> None:
    with pytest.raises(fehler_typ):
        _quelle(server_port).lade(f"http://public.example{pfad}")


def test_groessenlimit(server_port: int) -> None:
    with pytest.raises(QuelleNichtLesbarError, match="Größenlimit"):
        _quelle(server_port, max_bytes=1000).lade("http://public.example/gross")


def test_timeout_bei_langsamer_antwort(server_port: int) -> None:
    with pytest.raises(QuelleZeitueberschreitungError):
        _quelle(server_port, timeout_sekunden=0.3).lade("http://public.example/langsam")


def test_gesamtfrist_gilt_auch_beim_tropfenden_download(server_port: int) -> None:
    start = time.monotonic()
    with pytest.raises(QuelleZeitueberschreitungError):
        _quelle(server_port, timeout_sekunden=0.5).lade("http://public.example/tropfen")
    assert time.monotonic() - start < 2.0


@pytest.mark.parametrize("pfad", ["/weiter-oeffentlich", "/weiter-relativ"])
def test_folgt_gueltigen_weiterleitungen(server_port: int, pfad: str) -> None:
    verbindungen: list[tuple[str, str, int, str]] = []

    text = _quelle(server_port, verbindungen).lade(f"http://public.example{pfad}")

    assert text.startswith("Überschrift")
    assert len(verbindungen) == 2


@pytest.mark.parametrize("pfad", ["/weiter-privat", "/weiter-loopback", "/weiter-schema"])
def test_weiterleitung_auf_verbotenes_ziel_wird_blockiert(server_port: int, pfad: str) -> None:
    verbindungen: list[tuple[str, str, int, str]] = []

    with pytest.raises(QuelleNichtErlaubtError):
        _quelle(server_port, verbindungen).lade(f"http://public.example{pfad}")

    assert len(verbindungen) == 1


def test_weiterleitung_von_https_auf_http_wird_blockiert(server_port: int) -> None:
    def verbinder(schema, host, port, ip, timeout):
        return http.client.HTTPConnection("127.0.0.1", server_port, timeout=timeout)

    quelle = HttpArtikelQuelle(resolver=_resolver, verbinder=verbinder)
    with pytest.raises(QuelleNichtErlaubtError, match="https auf http"):
        quelle.lade("https://secure.example/weiter-http")


def test_zu_viele_weiterleitungen(server_port: int) -> None:
    with pytest.raises(QuelleNichtLesbarError, match="Weiterleitungen"):
        _quelle(server_port, max_weiterleitungen=3).lade("http://public.example/weiter-schleife")


def test_weiterleitung_ohne_ziel(server_port: int) -> None:
    with pytest.raises(QuelleNichtLesbarError):
        _quelle(server_port).lade("http://public.example/weiter-ohne-ziel")


@pytest.mark.parametrize(
    "link",
    [
        "http://intern.example/artikel",
        "http://gemischt.example/artikel",
        "http://v6lokal.example/artikel",
        "http://v6mapped.example/artikel",
        "http://metadata.example/latest/meta-data",
        "http://cgnat.example/artikel",
        "http://127.0.0.1/artikel",
        "ftp://public.example/artikel",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://user:pass@public.example/artikel",
        "http://public.example:8080/artikel",
        "https://public.example:80/artikel",
        "http:///artikel",
        "http://public.example/a b",
        "http://public.example/a\r\nX-Evil: 1",
        "http://[::1/artikel",
    ],
)
def test_verbotene_ziele_werden_vor_dem_verbinden_abgelehnt(server_port: int, link: str) -> None:
    verbindungen: list[tuple[str, str, int, str]] = []

    with pytest.raises(QuelleNichtErlaubtError):
        _quelle(server_port, verbindungen).lade(link)

    assert verbindungen == []


def test_nicht_aufloesbarer_host(server_port: int) -> None:
    with pytest.raises(QuelleNichtLesbarError, match="aufgelöst"):
        _quelle(server_port).lade("http://unbekannt.example/artikel")


def test_standard_verbinder_pinnt_validierte_ip(server_port: int) -> None:
    _Handler.empfangene_hosts.clear()
    verbinder = _standard_verbinder_fabrik(ssl_context=None)  # type: ignore[arg-type]

    verbindung = verbinder("http", "nirgendwo.invalid", server_port, "127.0.0.1", 2.0)
    try:
        verbindung.request("GET", "/artikel")
        assert verbindung.getresponse().status == 200
    finally:
        verbindung.close()

    assert _Handler.empfangene_hosts == [f"nirgendwo.invalid:{server_port}"]


def test_ungueltige_limits_werden_abgelehnt() -> None:
    with pytest.raises(ValueError):
        HttpArtikelQuelle(timeout_sekunden=0)
    with pytest.raises(ValueError):
        HttpArtikelQuelle(max_bytes=0)


def test_textextraktion_ohne_article_nutzt_gesamte_seite() -> None:
    assert extrahiere_text("<body><nav>x</nav><p>Hallo<br>Welt</p></body>") == "Hallo\nWelt"


def test_paywall_heuristik() -> None:
    lang = "Inhalt " * 400
    assert ist_paywall('<div class="paywall">', "Kurzer Anreißer")
    assert ist_paywall("<p>", "Jetzt abonnieren und weiterlesen")
    assert ist_paywall('<meta itemprop="isAccessibleForFree" content="false">', lang)
    assert not ist_paywall('<div class="paywall">', lang)
    assert not ist_paywall("<p>", "Freier, kurzer Artikel.")
