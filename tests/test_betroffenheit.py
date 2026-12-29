"""Comparing articles with the components of a repository."""

import json
import socket
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from time import monotonic
from urllib.parse import quote

import httpx
import pytest

from cio_info_agent.application.ports.betroffenheit_ports import (
    Bestand, BestandNichtLesbarError, Bestandteil, Produkt, ProduktdetailsNichtLesbarError,
)
from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError, LLMNichtErreichbarError,
)
from cio_info_agent.application.services import betroffenheit_service as betroffenheit_modul
from cio_info_agent.application.services.betroffenheit_service import BetroffenheitService
from cio_info_agent.application.services.briefing_format import formatiere_briefing, sichtbare_laenge
from cio_info_agent.application.services.briefing_service import BriefingService
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.quelle import Quelle
from cio_info_agent.domain.artikel.relevanz_score import RelevanzScore
from cio_info_agent.domain.betroffenheit.betroffenheit import (
    Betroffenheit, BetroffenheitStufe, bereiche_der_linie, ist_verwundbar,
)
from cio_info_agent.infrastructure.bestand import bsi_produktdetails
from cio_info_agent.infrastructure.bestand import git_repository as git_repository_modul
from cio_info_agent.infrastructure.bestand.bsi_produktdetails import BsiProduktdetails
from cio_info_agent.infrastructure.bestand.git_repository import GitRepositoryQuelle
from cio_info_agent.infrastructure.llm.llm_common import LLMAdapterBase
from cio_info_agent.infrastructure.persistence.artikel_repository import ArtikelRepository
from cio_info_agent.infrastructure.persistence.briefing_repository import BriefingRepository
from cio_info_agent.infrastructure.persistence.connection import create_connection
from cio_info_agent.infrastructure.runtime import _hinweis_nicht_abgeglichen

NOW = datetime(2026, 11, 30, 3, tzinfo=timezone.utc)
MONTAG = date(2026, 11, 30)


# --- Versions ---


@pytest.mark.parametrize(("version", "bereiche", "erwartet"), [
    ("5.0.3", ("<5.0.5",), True),
    ("5.0.5", ("<5.0.5",), False),
    ("5.0.5", ("<=5.0.5",), True),
    ("5.0", ("5.0.0",), True),
    ("22.12.0", (">=22.0 <22.12.1",), True),
    ("23.0.0", (">=22.0 <22.12.1",), False),
    # One limit per release line: 22.13 is fixed although it is below 24.1.
    ("22.13.0", ("<20.19.1", "<22.12.1", "<24.1.0"), False),
    ("22.12.0", ("<20.19.1", "<22.12.1", "<24.1.0"), True),
    ("18.0.0", ("<20.19.1", "<22.12.1"), True),
    ("21.0.0", ("<20.19.1", "<22.12.1"), False),
    ("26.0.0", ("<20.19.1", "<22.12.1"), False),
    ("9.0.4", ("<9.1.2", "<9.0.2"), False),
    ("9.0.1", ("<9.1.2", "<9.0.2"), True),
    ("1.2.3", (), False),
    ("1.2.3", ("alle Versionen",), False),
    ("latest", ("<2",), False),
    # Limits in words; a range that is not fully understood proves nothing.
    ("4.17.21", ("prior to 4.17.21",), False),
    ("4.17.20", ("vor Version 4.17.21",), True),
    ("4.17.21", ("up to 4.17.21",), True),
    ("5.3.2", ("fixed in 5.3.2",), False),
    ("8.0.1", ("<8.0 U3m",), False),
    # A lower limit alone, also as one half of a split range.
    ("19.0.5", (">=19.0",), False),
    ("20.19.5", (">=20.0.0", "<20.19.1"), False),
    ("20.18.0", (">=20.0.0", "<20.19.1"), True),
    # A pre-release with the fix and one without it look the same.
    ("1.0.0-rc.5", ("<1.0.0",), False),
    ("1.0.0-rc.5", ("<=1.0.0",), False),
    ("1.0.0-rc.5", ("<1.0.1",), True),
])
def test_a_version_counts_as_vulnerable_only_if_that_is_certain(version, bereiche, erwartet) -> None:
    assert ist_verwundbar(version, bereiche) is erwartet


def test_only_the_ranges_of_the_own_release_line_are_shown() -> None:
    bereiche = ("<1.23.4", "<2.22.1", "<3.12.1")
    assert bereiche_der_linie("^3.13.0", bereiche) == ("<3.12.1",)
    assert bereiche_der_linie("7.1", bereiche) == bereiche
    assert bereiche_der_linie("latest", bereiche) == bereiche


# --- Comparison ---


def _artikel(titel: str, quelle: Quelle = Quelle.HEISE) -> Artikel:
    return Artikel.eingegangen(quelle, f"https://example.com/{quote(titel)}", titel, NOW, NOW).bewerte(
        RelevanzScore(9),
    )


class Repository:
    name = "Repo"
    fehler: Exception | None = None
    offen = False
    erwaehnt = {"Wolkendienst": 2, "Vault": 1}
    gesucht: list[str]

    def __init__(self) -> None:
        self.gesucht = []

    def __enter__(self):
        if self.fehler:
            raise self.fehler
        self.offen = True
        return self

    def __exit__(self, *args) -> None:
        self.offen = False

    def bestand(self) -> Bestand:
        return Bestand(
            npm=(Bestandteil("beispiel", "5.0.3", True), Bestandteil("beispiel-client", "1.4.0", True)),
            docker=(Bestandteil("beispielimage", "3-slim", False),),
            actions=(Bestandteil("acme/cache", "1.1.0", True),),
        )

    def zaehle_erwaehnungen(self, begriff: str) -> int:
        self.gesucht.append(begriff)
        return self.erwaehnt.get(begriff, 0)


class LLM:
    def __init__(self, antworten) -> None:
        self.antworten = antworten
        self.eingaben: list[tuple[str, str, str]] = []

    def nenne_betroffene_produkte(self, titel, beschreibung, details):
        self.eingaben.append((titel, beschreibung, details))
        antwort = self.antworten[titel] if isinstance(self.antworten, dict) else self.antworten
        if isinstance(antwort, Exception):
            raise antwort
        return antwort

    def fasse_zusammen(self, titel, beschreibung):
        return "Enterprise IT & Cyber", "Kurz"


class Details:
    def lies(self, artikel) -> str:
        return "Details"


def _pruefe(*produkte: Produkt) -> Betroffenheit:
    artikel = _artikel("A")
    return BetroffenheitService(Repository(), LLM(list(produkte)), Details()).pruefe([artikel])[artikel.id]


@pytest.mark.parametrize(("produkte", "stufe", "text"), [
    ([Produkt("Beispiel", npm=("BEISPIEL",), bereiche=("<4.5.9", "<5.0.5"))],
     BetroffenheitStufe.BETROFFEN, "Repo betroffen: beispiel 5.0.3 (verwundbar: <5.0.5)"),
    ([Produkt("Beispiel", npm=("beispiel",), bereiche=("<5.0.1",))],
     BetroffenheitStufe.ZU_PRUEFEN, "Repo prüfen: nutzt beispiel 5.0.3 (verwundbar: <5.0.1)"),
    ([Produkt("Cache", actions=("acme/cache/save@v1",))],
     BetroffenheitStufe.ZU_PRUEFEN, "Repo prüfen: nutzt acme/cache 1.1.0"),
    ([Produkt("Beispielimage", docker=("library/beispielimage:3",), bereiche=("<3.1.1",))],
     BetroffenheitStufe.ZU_PRUEFEN, "Repo prüfen: nutzt beispielimage 3-slim (verwundbar: <3.1.1)"),
    # The version of a client says nothing about the version of the server.
    ([Produkt("Beispielserver", clients=("beispiel-client",), bereiche=("<17.2",))],
     BetroffenheitStufe.ZU_PRUEFEN, "Repo prüfen: nutzt beispiel-client 1.4.0"),
    # A Python package or image with the same name as an npm package is another product.
    ([Produkt("Beispiel", docker=("beispiel",))], BetroffenheitStufe.KEIN_TREFFER, "Repo: kein Treffer"),
    ([Produkt("Wolkendienst")], BetroffenheitStufe.ERWAEHNT,
     "Repo: im Code erwähnt (Wolkendienst, 2 Dateien)"),
    ([Produkt("Vault")], BetroffenheitStufe.ERWAEHNT, "Repo: im Code erwähnt (Vault, 1 Datei)"),
    ([Produkt("Harmlos"), Produkt("Beispiel", npm=("beispiel",), bereiche=("<6",))],
     BetroffenheitStufe.BETROFFEN, "Repo betroffen: beispiel 5.0.3 (verwundbar: <6)"),
    ([], BetroffenheitStufe.KEIN_TREFFER, "Repo: kein Treffer"),
])
def test_products_are_compared_with_the_components(produkte, stufe, text) -> None:
    assert _pruefe(*produkte) == Betroffenheit(stufe, text)


def test_long_answers_of_the_llm_are_shortened() -> None:
    ergebnis = _pruefe(Produkt("Beispiel", npm=("beispiel",), bereiche=("<5.0.5 " + "x" * 500,)))
    assert len(ergebnis.text) <= 140


def test_the_llm_never_learns_the_components() -> None:
    llm = LLM([Produkt("Beispiel", npm=("beispiel",))])
    BetroffenheitService(Repository(), llm, Details()).pruefe([_artikel("A"), _artikel("B")])
    assert sorted(llm.eingaben) == [("A", "", "Details"), ("B", "", "Details")]


def test_unreadable_repository_is_never_an_all_clear() -> None:
    repository = Repository()
    repository.fehler = BestandNichtLesbarError("x")
    llm = LLM([])
    artikel = _artikel("A")
    ergebnis = BetroffenheitService(repository, llm, Details()).pruefe([artikel])
    assert ergebnis == {artikel.id: Betroffenheit(BetroffenheitStufe.NICHT_GEPRUEFT, "Repo: nicht geprüft")}
    assert llm.eingaben == []


def test_unexpected_error_costs_one_article_and_never_the_briefing() -> None:
    class Defekt(Repository):
        def zaehle_erwaehnungen(self, begriff: str) -> int:
            raise ValueError("embedded null character")

    a, b = _artikel("A"), _artikel("B")
    llm = LLM({"A": [Produkt("X")], "B": []})
    ergebnis = BetroffenheitService(Defekt(), llm, Details()).pruefe([a, b])
    assert [ergebnis[x.id].stufe.value for x in (a, b)] == ["nicht_geprueft", "kein_treffer"]


def test_failed_answers_only_affect_their_article_and_an_outage_ends_the_scan() -> None:
    artikel = [_artikel(str(i)) for i in range(30)]
    antworten = {str(i): LLMNichtErreichbarError("x") for i in range(30)}
    antworten |= {"0": LLMAntwortUngueltigError("x"), "1": []}
    llm, repository = LLM(antworten), Repository()
    ergebnis = BetroffenheitService(repository, llm, Details()).pruefe(artikel)
    assert [ergebnis[a.id].stufe.value for a in artikel] == [
        "nicht_geprueft", "kein_treffer", *["nicht_geprueft"] * 28,
    ]
    # Requests run in groups of five; the tenth failure in a row is in the third group.
    assert len(llm.eingaben) == 15
    assert not repository.offen


def test_short_overload_does_not_end_the_scan() -> None:
    artikel = [_artikel(str(i)) for i in range(12)]
    llm = LLM({str(i): LLMNichtErreichbarError("x") if i < 5 else [] for i in range(12)})
    ergebnisse = dict(BetroffenheitService(Repository(), llm, Details()).pruefe_einzeln(artikel))
    assert [a.titel for a in ergebnisse] == [str(i) for i in range(5, 12)]


def test_scan_stops_in_time_and_keeps_its_results(monkeypatch) -> None:
    uhr = iter(range(0, 6000, 400))
    monkeypatch.setattr(betroffenheit_modul, "monotonic", lambda: next(uhr))
    llm = LLM([])
    artikel = [_artikel(str(i)) for i in range(30)]
    ergebnisse = list(BetroffenheitService(Repository(), llm, Details()).pruefe_einzeln(artikel))
    assert len(ergebnisse) == len(llm.eingaben) == 5


@pytest.mark.parametrize(("produkt", "stufe"), [
    (Produkt("Beispiel", npm=("beispiel",)), "zu_pruefen"),
    (Produkt("Wolkendienst"), "nicht_geprueft"), (Produkt("Fremdes"), "nicht_geprueft"),
])
def test_without_the_published_details_only_a_match_counts(produkt, stufe) -> None:
    class Gestoert(Details):
        def lies(self, artikel) -> str:
            raise ProduktdetailsNichtLesbarError("x")

    artikel = _artikel("A")
    ergebnis = BetroffenheitService(Repository(), LLM([produkt]), Gestoert()).pruefe([artikel])
    assert ergebnis[artikel.id].stufe.value == stufe


# --- Reading a real Git repository ---

LOCKFILE = """lockfileVersion: '9.0'

importers:

  .:
    dependencies:
      beispiel:
        specifier: ^5.0.0
        version: 5.0.3(partner@2.0.0)

packages:

  '@acme/kern@7.1.0':
    resolution: {integrity: sha512-x}
    engines: {node: '>=1'}

  beispiel@5.0.3:
    resolution: {integrity: sha512-x}

  beispiel@4.5.0:
    resolution: {integrity: sha512-x}

  tabelle@https://example.com/tabelle-0.2.0.tgz:
    resolution: {tarball: https://example.com/tabelle-0.2.0.tgz}
    version: 0.2.0

snapshots:

  beispiel@5.0.3(partner@2.0.0):
    dependencies:
      '@acme/kern': 7.1.0
"""


def _git(ordner, *argumente: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *argumente],
        cwd=ordner, check=True, capture_output=True,
    )


@pytest.fixture
def git_repository(tmp_path):
    ordner = tmp_path / "Quelle.git"
    dateien = {
        "pnpm-lock.yaml": LOCKFILE,
        "package.json": '{"engines": {"node": "^1.2.3"}, "packageManager": "pnpm@1.0.0+sha512.x"}',
        "apps/web/package.json": '{"name": "web"}',
        "docker/Dockerfile": (
            "ARG V=3.1.0\nFROM --platform=linux/amd64 registry.example/acme/basis:3-slim AS build\n"
            "FROM build AS test\nFROM datenbank:1.1.0@sha256:abc\nFROM laufzeit:${V}-klein\nFROM scratch\n"
        ),
        "compose.yaml": "services:\n  cache:\n    image: 'zwischenspeicher:2.0.1'\n",
        ".github/workflows/ci.yml": (
            "steps:\n  - uses: acme/checkout@0123abc # v1.0.1\n"
            "  - uses: acme/cache/save@v2\n  - uses: acme/setup@v3 # tag=v3.4.5 (pinned)\n"
            "  - uses: ./.github/actions/setup\n"
        ),
        "src/a.ts": "// Wolkendienst Stream\n", "src/blocks/b.ts": "const wolkendienst = 1;\n",
        "src/c.ts": "wolkendienste und aws\n", "docs/x.md": "Wolkendienst\n",
        "infra/x.ts": "// AWS\n", "yarn.lock": "wolkendienst@1\n",
    }
    for pfad, text in dateien.items():
        (ordner / pfad).parent.mkdir(parents=True, exist_ok=True)
        (ordner / pfad).write_text(text, encoding="utf-8")
    _git(ordner, "init", "--quiet")
    _git(ordner, "add", "-A")
    _git(ordner, "commit", "--quiet", "-m", "x")
    return ordner


def test_components_and_mentions_are_read_and_the_copy_is_deleted(git_repository, tmp_path) -> None:
    kopie = tmp_path / "kopie"
    quelle = GitRepositoryQuelle(git_repository.as_uri(), kopie)
    assert quelle.name == "Quelle"
    with quelle as repository:
        assert kopie.exists()
        bestand = repository.bestand()
        assert repository.zaehle_erwaehnungen("Wolkendienst") == 2
        # A short name only counts in its exact spelling.
        assert repository.zaehle_erwaehnungen("AWS") == 1
        assert repository.zaehle_erwaehnungen("--help") == 0
    assert not kopie.exists()
    assert bestand == Bestand(
        npm=(
            Bestandteil("@acme/kern", "7.1.0", True), Bestandteil("beispiel", "4.5.0", True),
            Bestandteil("beispiel", "5.0.3", True), Bestandteil("pnpm", "1.0.0", True),
            Bestandteil("tabelle", "", False),
        ),
        docker=(
            Bestandteil("basis", "3-slim", False), Bestandteil("datenbank", "1.1.0", True),
            Bestandteil("laufzeit", "", False), Bestandteil("node", "^1.2.3", False),
            Bestandteil("zwischenspeicher", "2.0.1", True),
        ),
        actions=(
            Bestandteil("acme/cache", "v2", False), Bestandteil("acme/checkout", "1.0.1", True),
            Bestandteil("acme/setup", "3.4.5", True),
        ),
    )


def test_failed_clone_names_no_address_and_leaves_nothing_behind(tmp_path) -> None:
    quelle = GitRepositoryQuelle((tmp_path / "geheim.git").as_uri(), tmp_path / "kopie")
    with pytest.raises(BestandNichtLesbarError) as fehler:
        quelle.__enter__()
    assert "geheim" not in str(fehler.value)
    assert not (tmp_path / "kopie").exists()


def test_leftovers_of_a_killed_scan_are_deleted_first(git_repository, tmp_path) -> None:
    kopie = tmp_path / "kopie"
    kopie.mkdir()
    rest = kopie / "rest"
    rest.write_text("alt")
    rest.chmod(0o444)
    with GitRepositoryQuelle(git_repository.as_uri(), kopie):
        assert not rest.exists()


def test_silent_server_only_costs_the_time_limit(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(git_repository_modul, "_TIMEOUT_SEKUNDEN", 1.5)
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"http://127.0.0.1:{server.getsockname()[1]}/x.git"
        beginn = monotonic()
        with pytest.raises(BestandNichtLesbarError, match="in time"):
            GitRepositoryQuelle(url, tmp_path / "kopie").__enter__()
        assert monotonic() - beginn < 12
    assert not (tmp_path / "kopie").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Only Windows refuses to delete open files")
def test_locked_file_costs_neither_the_results_nor_the_next_scan(
    git_repository, tmp_path, monkeypatch,
) -> None:
    monkeypatch.setattr(git_repository_modul.time, "sleep", lambda sekunden: None)
    kopie, artikel = tmp_path / "kopie", _artikel("A")
    service = BetroffenheitService(
        GitRepositoryQuelle(git_repository.as_uri(), kopie), LLM([]), Details(),
    )

    class HaeltDateiOffen(Details):
        def lies(self, artikel) -> str:
            self.datei = open(kopie / "HEAD")
            return ""

    details = HaeltDateiOffen()
    service._details = details
    assert service.pruefe([artikel])[artikel.id].stufe == BetroffenheitStufe.KEIN_TREFFER
    assert kopie.exists()
    details.datei.close()
    service._details = Details()
    assert service.pruefe([artikel])[artikel.id].stufe == BetroffenheitStufe.KEIN_TREFFER
    assert not kopie.exists()


def test_repository_without_a_known_lockfile_is_not_readable(git_repository, tmp_path) -> None:
    _git(git_repository, "rm", "-q", "pnpm-lock.yaml")
    _git(git_repository, "commit", "-qm", "y")
    with GitRepositoryQuelle(git_repository.as_uri(), tmp_path / "kopie") as repository:
        with pytest.raises(BestandNichtLesbarError):
            repository.bestand()


# --- BSI details ---


def _bsi(link: str, quelle: Quelle = Quelle.BSI) -> Artikel:
    return Artikel.eingegangen(quelle, link, "[NEU] [hoch] Node.js: Lücke", NOW, NOW)


def test_affected_products_of_an_advisory_are_read_with_the_named_one_first(monkeypatch) -> None:
    def produkt(name, nummer):
        return {"name": name, "product": {"name": name, "product_id": nummer}}

    daten = {"product_tree": {"branches": [
        {"name": "Debian", "branches": [produkt("Debian Linux", "T1")]},
        {"name": "Open Source", "branches": [{"name": "Node.js", "branches": [
            produkt("Open Source Node.js <26.12.1", "T2"),
            produkt("Open Source Node.js 26.12.1", "T2-fixed"),
        ]}]},
    ]}}
    aufrufe = []

    def get(url, timeout):
        aufrufe.append(url)
        return httpx.Response(200, json=daten, request=httpx.Request("GET", url))

    monkeypatch.setattr(bsi_produktdetails.httpx, "get", get)
    link = "https://wid.cert-bund.de/portal/wid/securityadvisory?name=WID-SEC-2026-4117"
    assert BsiProduktdetails().lies(_bsi(link)).splitlines() == [
        "Open Source Node.js <26.12.1", "Debian Linux",
    ]
    assert aufrufe == ["https://wid.cert-bund.de/.well-known/csaf/white/2026/wid-sec-w-2026-4117.json"]
    assert BsiProduktdetails().lies(_bsi(link, Quelle.HEISE)) == ""
    assert BsiProduktdetails().lies(_bsi("https://bsi.example/x")) == ""
    assert len(aufrufe) == 1


@pytest.mark.parametrize("antwort", [
    httpx.Response(404), httpx.Response(200, text="<html>"), httpx.Response(200, json=[]),
    httpx.Response(200, json={"product_tree": None}),
])
def test_missing_details_do_not_stop_the_scan(monkeypatch, antwort) -> None:
    def get(url, timeout):
        antwort.request = httpx.Request("GET", url)
        return antwort

    monkeypatch.setattr(bsi_produktdetails.httpx, "get", get)
    assert BsiProduktdetails().lies(_bsi("https://x.example/?name=WID-SEC-2026-1")) == ""


@pytest.mark.parametrize("antwort", [
    httpx.Response(503), httpx.Response(429), httpx.ConnectTimeout("x"), httpx.ReadError("x"),
])
def test_passing_failure_is_not_taken_for_missing_details(monkeypatch, antwort) -> None:
    def get(url, timeout):
        if isinstance(antwort, Exception):
            raise antwort
        antwort.request = httpx.Request("GET", url)
        return antwort

    monkeypatch.setattr(bsi_produktdetails.httpx, "get", get)
    with pytest.raises(ProduktdetailsNichtLesbarError):
        BsiProduktdetails().lies(_bsi("https://x.example/?name=WID-SEC-2026-1"))


# --- Answer of the LLM ---


class Adapter(LLMAdapterBase):
    def __init__(self, antwort: str) -> None:
        self.antwort = antwort

    def _text(self, system, text, max_tokens=0) -> str:
        return self.antwort


def test_products_are_parsed_from_the_answer() -> None:
    antwort = '```json\n{"produkte": [{"name": "Beispiel", "npm": ["beispiel"], "docker": null, "bereiche": ["<5"]}]}\n```'
    assert Adapter(antwort).nenne_betroffene_produkte("T", "B", "") == [
        Produkt("Beispiel", npm=("beispiel",), bereiche=("<5",)),
    ]
    viele = Adapter(json.dumps({"produkte": [{"name": str(i), "npm": ["x"] * 50} for i in range(12)]}))
    produkte = viele.nenne_betroffene_produkte("T", "B", "")
    # A shortened list would turn into a false all-clear.
    assert len(produkte) == 12 and len(produkte[0].npm) == 50
    assert Adapter('{"produkte": []}').nenne_betroffene_produkte("T", "B", "D") == []


@pytest.mark.parametrize("antwort", [
    "keine", "{}", '{"produkte": {}}', '{"produkte": ["x"]}', '{"produkte": [{"name": ""}]}',
    '{"produkte": [{"name": "x", "npm": "beispiel"}]}', '{"produkte": [{"name": "Foo\\u0000Bar"}]}',
    '{"produkte": [{"name": "x", "bereiche": ["\\ud800"]}]}', '{"produkte": null}',
])
def test_unusable_answers_are_no_empty_result(antwort) -> None:
    with pytest.raises(LLMAntwortUngueltigError):
        Adapter(antwort).nenne_betroffene_produkte("T", "B", "")


# --- In the briefing ---


def test_every_item_of_the_briefing_shows_its_stored_result(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo, repo = ArtikelRepository(connection), BriefingRepository(connection)
    warnung = _artikel("[kritisch] Beispiel", Quelle.BSI)
    news = _artikel("News")
    for artikel in (warnung, news):
        artikel_repo.speichere(artikel)
    llm = LLM({warnung.titel: [Produkt("Beispiel", npm=("beispiel",), bereiche=("<5.0.5",))], "News": []})
    scan = BetroffenheitService(Repository(), llm, Details())
    BriefingService(repo, llm, scan).erstelle(MONTAG)
    _, text, eintraege = repo.lade(MONTAG)
    nachricht = formatiere_briefing(MONTAG, text, eintraege, repo.warnungen(MONTAG), repo.betroffenheit(MONTAG))
    connection.close()
    assert (
        "• [Beispiel](https://example.com/%5Bkritisch%5D%20Beispiel)\n"
        "🛑 Repo betroffen: beispiel 5\\.0\\.3 \\(verwundbar: <5\\.0\\.5\\)"
    ) in nachricht
    assert "⭐ Relevanz 9/10\n✅ Repo: kein Treffer\n>Kurz" in nachricht


def test_scan_results_count_towards_the_message_limit(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo, repo = ArtikelRepository(connection), BriefingRepository(connection)
    for i in range(60):
        artikel_repo.speichere(_artikel(f"[kritisch]{i:03}" + "W" * 60, Quelle.BSI))
    lang = LLM([Produkt("Beispiel", npm=("beispiel",), bereiche=("<5.0.5 " + "x" * 200,))])
    BriefingService(repo, lang, BetroffenheitService(Repository(), lang, Details())).erstelle(MONTAG)
    _, text, eintraege = repo.lade(MONTAG)
    warnungen = repo.warnungen(MONTAG)
    laenge = sichtbare_laenge(
        formatiere_briefing(MONTAG, text, eintraege, warnungen, repo.betroffenheit(MONTAG)),
    )
    connection.close()
    assert 3700 < laenge <= 4000
    assert 10 < len(warnungen) < 40


def test_longest_possible_message_without_warnings_fits(tmp_path) -> None:
    connection = create_connection(tmp_path / "test.db")
    artikel_repo, repo = ArtikelRepository(connection), BriefingRepository(connection)

    class LangesLLM(LLM):
        def fasse_zusammen(self, titel, beschreibung):
            if int(titel[:2]) < 5:
                return ("Real Estate & ESG" if titel[1] == "0" else "Enterprise IT & Cyber"), "z" * 300
            raise LLMAntwortUngueltigError("x")

    # The unusable ones rank first, so that all of them are skipped and named.
    for i in range(30):
        artikel_repo.speichere(Artikel.eingegangen(
            Quelle.BSI, f"https://example.com/{i}", f"{i:02}[hoch]" + "T" * 300,
            NOW, NOW + timedelta(minutes=i),
        ).bewerte(RelevanzScore(10)))
    llm = LangesLLM([Produkt("Beispiel", npm=("beispiel",), bereiche=("<5.0.5 " + "x" * 200,))])
    BriefingService(repo, llm, BetroffenheitService(Repository(), llm, Details())).erstelle(
        MONTAG, True,
        f"{_hinweis_nicht_abgeglichen(1000)} Hinweis: 1000 Artikel konnten nicht bewertet werden.",
    )
    _, text, eintraege = repo.lade(MONTAG)
    assert len(eintraege) == 5 and "weitere" in text
    laenge = sichtbare_laenge(
        formatiere_briefing(MONTAG, text, eintraege, (), repo.betroffenheit(MONTAG)),
    )
    connection.close()
    assert 3600 < laenge <= 4000
