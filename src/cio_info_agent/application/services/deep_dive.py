"""Deep-Dive use case (FR8/FR9): explain one article of a sent briefing in depth.

The user references an article of a given day's briefing by its exact link,
its 1-based position in the briefing, or its unique title (case-insensitive).
The service loads the public article text and asks the LLM for a deep dive.
Every recognised failure is answered with a user-facing German message
instead of an exception; unexpected errors are deliberately not swallowed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from cio_info_agent.application.ports.deep_dive_ports import (
    ArtikelQuelleError,
    ArtikelQuellePort,
    QuelleNichtErlaubtError,
    QuelleNichtErreichbarError,
    QuelleNichtGefundenError,
    QuelleNichtLesbarError,
    QuellePaywallError,
    QuelleZeitueberschreitungError,
    QuelleZugriffVerweigertError,
    VersendeteArtikelRepositoryPort,
)
from cio_info_agent.application.ports.llm_port import (
    LLMAntwortUngueltigError,
    LLMNichtErreichbarError,
    LLMPort,
)
from cio_info_agent.application.services.briefing_format import sichtbarer_titel, warnungstitel
from cio_info_agent.domain.artikel.artikel import Artikel

_NUMMER_PATTERN = re.compile(r"^(?:nr\.?\s*|#)?\s*(\d+)\.?$", re.IGNORECASE)

_NUR_BRIEFING_ARTIKEL = "Deep Dives sind nur zu Artikeln aus dem heutigen Briefing möglich."

_CODE = re.compile(
    r"^[ \t]*```[^`\n]*\n(.*?)\n?(?:^[ \t]*```[ \t]*$|\Z)|```([^`\n]+)```|`([^`\n]+)`",
    re.MULTILINE | re.DOTALL,
)
_MARKDOWN_ZEILEN = (
    # Horizontal rules and table separators disappear together with their line.
    (re.compile(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*(?:\n|\Z)", re.MULTILINE), ""),
    (re.compile(r"^[ \t]*\|(?:[ \t]*:?-{2,}:?[ \t]*\|)+[ \t]*(?:\n|\Z)", re.MULTILINE), ""),
    (re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$", re.MULTILINE), r"\1"),
    # "> 90 %" and ">= 2.3" are comparisons, not quotes.
    (re.compile(r"^[ \t]*>(?![ \t]*[=\d])[ \t]?", re.MULTILINE), ""),
    (re.compile(r"^([ \t]*)[-*+][ \t]+", re.MULTILINE), r"\1• "),
)
_MARKDOWN_INLINE = (
    (re.compile(r"(?<![\w*])\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\*)(?:(?<=:\*\*)|(?!\w))"), r"\1"),
    (re.compile(r"(?<![\w*])\*(?=[\w„\"(\x00])([^*\n]+?)(?<=\S)\*(?![\w*]|\.\w)"), r"\1"),
    (re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)(?:[ \t]+\"[^\"\n]*\")?\)"), r"\1 (\2)"),
)

_QUELLEN_FEHLERTEXTE: dict[type[ArtikelQuelleError], str] = {
    QuelleNichtGefundenError: (
        "Der Artikel ist unter seinem Link nicht mehr verfügbar. "
        "Ein Deep Dive ist deshalb leider nicht möglich."
    ),
    QuelleNichtErreichbarError: (
        "Die Quelle ist derzeit nicht erreichbar. Bitte versuche es später erneut."
    ),
    QuelleZeitueberschreitungError: (
        "Die Quelle hat nicht rechtzeitig geantwortet. Bitte versuche es später erneut."
    ),
    QuellePaywallError: (
        "Der Artikel liegt hinter einer Bezahlschranke. Ich umgehe keine Paywalls – "
        "bitte lies ihn direkt über den Link."
    ),
    QuelleZugriffVerweigertError: (
        "Die Quelle verweigert den Zugriff auf den Artikel oder verlangt zuerst eine "
        "Zustimmung im Browser. Bitte lies ihn direkt über den Link."
    ),
    QuelleNichtErlaubtError: (
        "Der Link des Artikels verweist auf keine erlaubte öffentliche Adresse und wird "
        "aus Sicherheitsgründen nicht abgerufen."
    ),
    QuelleNichtLesbarError: (
        "Der Artikel konnte nicht als lesbarer Text geladen werden. "
        "Bitte lies ihn direkt über den Link."
    ),
}

_QUELLEN_FEHLER_ALLGEMEIN = (
    "Der Artikel konnte nicht geladen werden. Bitte versuche es später erneut."
)


@dataclass(frozen=True)
class _Aufloesung:
    artikel: Artikel | None = None
    meldung: str | None = None


def _datum_text(datum: date) -> str:
    return datum.strftime("%d.%m.%Y")


def _normalisiere_titel(titel: str) -> str:
    return " ".join(titel.split()).casefold()


def _als_klartext(text: str) -> str:
    """Remove common Markdown: the answer is sent to Telegram as plain text.

    Code is set aside first, because commands and paths must not change.
    """
    code: list[str] = []

    def merke(treffer: re.Match[str]) -> str:
        code.append(next(teil for teil in treffer.groups() if teil is not None))
        return f"\x00{len(code) - 1}\x00"

    text = _CODE.sub(merke, text.replace("\x00", ""))
    for muster, ersatz in (*_MARKDOWN_ZEILEN, *_MARKDOWN_INLINE):
        text = muster.sub(ersatz, text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return re.sub(r"\x00(\d+)\x00", lambda treffer: code[int(treffer[1])], text).strip()


class DeepDiveService:
    """Answers a deep-dive request for one article of a sent briefing."""

    def __init__(
        self,
        repository: VersendeteArtikelRepositoryPort,
        source: ArtikelQuellePort,
        llm: LLMPort,
    ) -> None:
        self._repository = repository
        self._source = source
        self._llm = llm

    def beantworte(self, referenz: str, datum: date) -> str:
        """Return a German deep-dive answer, or a German explanation why none is possible."""
        referenz = (referenz or "").strip()
        if not referenz:
            return (
                "Bitte gib an, welchen Artikel du vertiefen möchtest – "
                "per Nummer im Briefing, Link oder exaktem Titel."
            )

        warnungen = self._repository.warnungen_fuer_datum(datum)
        gesucht = _normalisiere_titel(referenz)
        # Different warnings can share a title; a link is unique.
        links = [w.link for w in warnungen if w.link == referenz] or [
            w.link for w in warnungen
            if gesucht in (_normalisiere_titel(w.titel), _normalisiere_titel(warnungstitel(w.titel)))
        ]
        if links:
            return "\n".join([
                "Zu BSI-Warnungen ist kein Deep Dive möglich, weil die BSI-Seite keinen "
                "auslesbaren Text liefert. Alle Details findest du direkt dort:", *links,
            ])

        artikel_liste = list(self._repository.artikel_fuer_datum(datum))
        if not artikel_liste and warnungen:
            return (
                f"Das Briefing vom {_datum_text(datum)} enthält keine zusammengefassten Nachrichten, "
                "zu denen ein Deep Dive möglich ist. Details findest du über die Links im Briefing."
            )
        if not artikel_liste:
            return (
                f"Für den {_datum_text(datum)} liegen keine versendeten Artikel vor. "
                f"{_NUR_BRIEFING_ARTIKEL}"
            )

        aufloesung = self._loese_auf(referenz, artikel_liste, datum)
        if aufloesung.artikel is None:
            assert aufloesung.meldung is not None
            return aufloesung.meldung
        artikel = aufloesung.artikel

        try:
            text = self._source.lade(artikel.link)
        except ArtikelQuelleError as fehler:
            return self._quellen_meldung(fehler, artikel)

        if not text or not text.strip():
            return self._quellen_meldung(QuelleNichtLesbarError("leerer Text"), artikel)

        try:
            vertiefung = self._llm.vertiefe(artikel.titel, text)
        except LLMNichtErreichbarError:
            return (
                "Der Sprachdienst ist gerade nicht erreichbar. "
                "Bitte versuche den Deep Dive später erneut."
            )
        except LLMAntwortUngueltigError:
            return (
                "Der Sprachdienst hat keine verwertbare Antwort geliefert. "
                "Bitte versuche den Deep Dive später erneut."
            )

        vertiefung = _als_klartext(vertiefung or "")
        if not vertiefung:
            return (
                "Der Sprachdienst hat keine verwertbare Antwort geliefert. "
                "Bitte versuche den Deep Dive später erneut."
            )

        return f"Deep Dive: {artikel.titel}\n{artikel.link}\n\n{vertiefung}"

    def _loese_auf(self, referenz: str, artikel_liste: list[Artikel], datum: date) -> _Aufloesung:
        for artikel in artikel_liste:
            if artikel.link == referenz:
                return _Aufloesung(artikel=artikel)

        nummer_treffer = _NUMMER_PATTERN.match(referenz)
        if nummer_treffer:
            nummer = int(nummer_treffer.group(1))
            if 1 <= nummer <= len(artikel_liste):
                return _Aufloesung(artikel=artikel_liste[nummer - 1])
            return _Aufloesung(
                meldung=(
                    f"Im Briefing vom {_datum_text(datum)} gibt es keinen Artikel Nr. {nummer}. "
                    f"Gültig sind die Nummern 1 bis {len(artikel_liste)}."
                )
            )

        gesucht = _normalisiere_titel(referenz)
        treffer = [
            (position, artikel)
            for position, artikel in enumerate(artikel_liste, start=1)
            if (
                _normalisiere_titel(artikel.titel) == gesucht
                or (
                    sichtbarer_titel(artikel.titel) != artikel.titel
                    and _normalisiere_titel(sichtbarer_titel(artikel.titel)) == gesucht
                )
            )
        ]
        if len(treffer) == 1:
            return _Aufloesung(artikel=treffer[0][1])
        if len(treffer) > 1:
            nummern = ", ".join(str(position) for position, _ in treffer)
            return _Aufloesung(
                meldung=(
                    f"Der Titel ist im Briefing vom {_datum_text(datum)} nicht eindeutig "
                    f"(Nummern {nummern}). Bitte wähle den Artikel per Nummer oder Link."
                )
            )
        return _Aufloesung(
            meldung=(
                f"Ich habe im Briefing vom {_datum_text(datum)} keinen passenden Artikel gefunden. "
                f"Bitte nenne die Nummer, den Link oder den exakten Titel. {_NUR_BRIEFING_ARTIKEL}"
            )
        )

    @staticmethod
    def _quellen_meldung(fehler: ArtikelQuelleError, artikel: Artikel) -> str:
        for fehler_typ, meldung in _QUELLEN_FEHLERTEXTE.items():
            if isinstance(fehler, fehler_typ):
                return f"{meldung}\n{artikel.link}"
        return f"{_QUELLEN_FEHLER_ALLGEMEIN}\n{artikel.link}"
