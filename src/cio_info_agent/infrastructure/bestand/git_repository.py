"""Read-only, temporary copy of the scanned repository.

Every scan loads the current state and deletes it afterwards. What a killed
process leaves behind is deleted at the next start or scan. Access uses the
credentials that Git has stored for the user; this application never sees them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryFile

from cio_info_agent.application.ports.betroffenheit_ports import (
    Bestand,
    BestandNichtLesbarError,
    Bestandteil,
)

LOG = logging.getLogger(__name__)
_TIMEOUT_SEKUNDEN = 120
_LOESCHVERSUCHE = 5
_LOCK_PAKET = re.compile(r"^  '?((?:@[^/@'\s]+/)?[^@'\s/]+)@([^'\s]+?)'?:[ \t]*$", re.MULTILINE)
_FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.MULTILINE | re.IGNORECASE)
_ARG = re.compile(r"\$\{?\w+")
_IMAGE = re.compile(r"""^[ \t-]*(?:image|container):[ \t]*["']?([\w./:@$\{\}-]+)""", re.MULTILINE)
_USES = re.compile(r"""uses:[ \t]*["']?([\w.-]+/[\w./-]+)@([^\s"'#]+)["']?(?:[ \t]+#(.*))?[ \t]*$""", re.MULTILINE)
_VERSION_IM_KOMMENTAR = re.compile(r"\bv?(\d+(?:\.\d+)+)")
_EXAKTE_VERSION = re.compile(r"v?\d+\.\d+\.\d+\S*")
# Documentation and generated files mention products without using them.
_SUCHE_OHNE = (
    ":(exclude)*.md", ":(exclude)*.lock", ":(exclude)*-lock.*", ":(exclude)*.svg", ":(exclude)*.pdf",
)


class GitRepositoryQuelle:
    def __init__(self, url: str, ordner: str | Path) -> None:
        """`ordner` belongs to the scan alone: it is deleted before and after each one."""
        self._url = url
        self._ordner = Path(ordner)
        self.name = url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")

    def __enter__(self) -> "GitRepositoryQuelle":
        if not self.loesche_kopie():
            raise BestandNichtLesbarError("An earlier copy could not be deleted.")
        try:
            self._ordner.mkdir(parents=True)
            self._git(
                "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30",
                "clone", "--quiet", "--bare", "--depth", "1", "--", self._url, ".",
            )
        except OSError as exc:
            self.loesche_kopie()
            raise BestandNichtLesbarError(f"No folder for the copy: {type(exc).__name__}") from exc
        except BestandNichtLesbarError:
            self.loesche_kopie()
            raise
        return self

    def __exit__(self, *args: object) -> None:
        self.loesche_kopie()

    def loesche_kopie(self) -> bool:
        """Delete the copy; a file that stays locked is left to the next attempt."""
        for versuch in range(_LOESCHVERSUCHE):
            if versuch:
                time.sleep(0.5)
            try:
                shutil.rmtree(self._ordner, onexc=_loesche_schreibgeschuetzte)
            except FileNotFoundError:
                return True
            except OSError as exc:
                fehler = type(exc).__name__
            else:
                return True
        LOG.error("The copy of the scanned repository could not be deleted: %s", fehler)
        return False

    def bestand(self) -> Bestand:
        pfade = self._git("ls-tree", "-r", "--name-only", "-z", "HEAD").split("\0")
        npm: set[Bestandteil] = set()
        werkzeuge: set[Bestandteil] = set()
        docker: set[Bestandteil] = set()
        actions: set[Bestandteil] = set()
        for pfad in pfade:
            datei = pfad.rsplit("/", 1)[-1].lower()
            if datei == "pnpm-lock.yaml":
                npm |= {_lies_lock_eintrag(n, v) for n, v in _LOCK_PAKET.findall(self._lies(pfad))}
            elif datei == "package.json":
                laufzeit, werkzeug = _lies_package_json(self._lies(pfad))
                docker |= laufzeit
                werkzeuge |= werkzeug
            elif "dockerfile" in datei:
                docker |= _lies_dockerfile(self._lies(pfad))
            elif datei.endswith((".yml", ".yaml")):
                text = self._lies(pfad)
                docker |= {_lies_image(image) for image in _IMAGE.findall(text)}
                if pfad.startswith(".github/"):
                    actions |= {_lies_action(*treffer) for treffer in _USES.findall(text)}
        if not npm:
            # "No match" would be a false all-clear for a repository that is not understood.
            raise BestandNichtLesbarError("No pnpm lockfile with packages found.")
        return Bestand(*(tuple(sorted(t, key=lambda b: (b.name, b.version))) for t in (npm | werkzeuge, docker, actions)))

    def zaehle_erwaehnungen(self, begriff: str) -> int:
        # Short names such as AWS or SAP are only distinctive in their exact spelling.
        schreibweise = ["-i"] if len(begriff) > 3 else []
        ausgabe = self._git(
            "grep", "--name-only", "-z", "-I", *schreibweise, "-w", "-F", "-e", begriff, "HEAD", "--", ".",
            *_SUCHE_OHNE, erlaubte_codes=(0, 1),
        )
        return ausgabe.count("\0")

    def _lies(self, pfad: str) -> str:
        return self._git("show", f"HEAD:{pfad}").replace("\r\n", "\n")

    def _git(self, *argumente: str, erlaubte_codes: tuple[int, ...] = (0,)) -> str:
        umgebung = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        # Never wait for a login that nobody would see.
        umgebung |= {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
        # A file instead of a pipe: helper processes of Git inherit the output, and
        # reading a pipe would wait for them even after the time limit.
        with TemporaryFile() as ausgabe:
            try:
                prozess = subprocess.Popen(
                    ["git", *argumente], cwd=self._ordner, env=umgebung, stdin=subprocess.DEVNULL,
                    stdout=ausgabe, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    start_new_session=True,
                )
            except (OSError, ValueError) as exc:
                raise BestandNichtLesbarError(f"git could not be started: {type(exc).__name__}") from exc
            try:
                code = prozess.wait(_TIMEOUT_SEKUNDEN)
            except subprocess.TimeoutExpired as exc:
                _beende_mit_kindern(prozess)
                raise BestandNichtLesbarError("git did not finish in time") from exc
            if code not in erlaubte_codes:
                raise BestandNichtLesbarError(f"git failed with code {code}")
            ausgabe.seek(0)
            return ausgabe.read().decode("utf-8", errors="replace")


def _beende_mit_kindern(prozess: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(prozess.pid)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        os.killpg(prozess.pid, signal.SIGKILL)
    prozess.kill()
    prozess.wait()


def _loesche_schreibgeschuetzte(funktion, pfad: str, fehler: BaseException) -> None:
    """Git marks its object files as read-only, which prevents the deletion on Windows."""
    if not isinstance(fehler, PermissionError):
        raise fehler
    os.chmod(pfad, stat.S_IWRITE)
    funktion(pfad)


def _bestandteil(name: str, version: str) -> Bestandteil:
    return Bestandteil(name, version, _EXAKTE_VERSION.fullmatch(version) is not None)


def _lies_package_json(text: str) -> tuple[set[Bestandteil], set[Bestandteil]]:
    """Return the required Node.js version and the package manager."""
    try:
        daten = json.loads(text)
    except ValueError:
        return set(), set()
    if not isinstance(daten, dict):
        return set(), set()
    engines = daten.get("engines")
    node = engines.get("node") if isinstance(engines, dict) else None
    laufzeit = {Bestandteil("node", node, False)} if isinstance(node, str) else set()
    name, _, version = str(daten.get("packageManager") or "").partition("@")
    werkzeug = {_bestandteil(name, version.split("+")[0])} if version else set()
    return laufzeit, werkzeug


def _lies_lock_eintrag(name: str, referenz: str) -> Bestandteil:
    """Read a key such as next@16.0.3(react@19.0.0); other sources have no version there."""
    version = referenz.partition("(")[0]
    return Bestandteil(name, version, True) if version[:1].isdigit() else Bestandteil(name, "", False)


def _lies_action(name: str, ref: str, kommentar: str) -> Bestandteil:
    version = _VERSION_IM_KOMMENTAR.search(kommentar)
    return _bestandteil("/".join(name.split("/")[:2]), version[1] if version else ref)


def _lies_image(image: str) -> Bestandteil:
    name, _, tag = image.partition("@")[0].rpartition("/")[2].partition(":")
    return _bestandteil(name, "" if _ARG.search(tag) else tag)


def _lies_dockerfile(text: str) -> set[Bestandteil]:
    stufen: set[str] = {"scratch"}
    ergebnis = set()
    for image, stufe in _FROM.findall(text):
        if image.lower() not in stufen:
            ergebnis.add(_lies_image(image))
        if stufe:
            stufen.add(stufe.lower())
    return ergebnis
