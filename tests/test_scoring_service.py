"""Tests for ScoringService: scoring, filtering, and per-Artikel LLM resilience."""

from __future__ import annotations

from datetime import datetime, timezone

from cio_info_agent.application.ports.llm_port import LLMAntwortUngueltigError, LLMNichtErreichbarError
from cio_info_agent.application.services.scoring_service import ScoringService
from cio_info_agent.domain.artikel.artikel import Artikel
from cio_info_agent.domain.artikel.artikel_status import ArtikelStatus
from cio_info_agent.domain.artikel.quelle import Quelle

_NOW = datetime(2026, 10, 24, 4, 0, tzinfo=timezone.utc)


class FakeLLMPort:
    """Returns pre-configured scores keyed by title, or raises a configured error."""

    def __init__(
        self,
        scores_je_titel: dict[str, int] | None = None,
        fehlerhafte_titel: dict[str, Exception] | None = None,
    ) -> None:
        self._scores_je_titel = scores_je_titel or {}
        self._fehlerhafte_titel = fehlerhafte_titel or {}

    def bewerte_relevanz(self, titel: str, beschreibung: str) -> int:
        if titel in self._fehlerhafte_titel:
            raise self._fehlerhafte_titel[titel]
        return self._scores_je_titel[titel]


class FakeArtikelRepository:
    """In-memory repository supporting the subset ScoringService needs."""

    def __init__(self, artikel_liste: list[Artikel]) -> None:
        self._artikel_je_id = {artikel.id: artikel for artikel in artikel_liste}

    def lies_alle_mit_status(self, status: ArtikelStatus) -> list[Artikel]:
        return [a for a in self._artikel_je_id.values() if a.status == status]

    def aktualisiere(self, artikel: Artikel) -> None:
        self._artikel_je_id[artikel.id] = artikel


def _eingegangener_artikel(titel: str, link: str) -> Artikel:
    return Artikel.eingegangen(
        quelle=Quelle.CIO_COM,
        link=link,
        titel=titel,
        veroeffentlicht_am=_NOW,
        eingegangen_am=_NOW,
    )


def test_relevant_artikel_stays_bewertet_as_a_candidate() -> None:
    artikel = _eingegangener_artikel("Critical BSI advisory", "https://example.com/1")
    repository = FakeArtikelRepository([artikel])
    service = ScoringService(FakeLLMPort(scores_je_titel={"Critical BSI advisory": 9}), repository)

    ergebnis = service.bewerte_und_filtere_alle()

    assert len(ergebnis.bewertete_artikel) == 1
    assert ergebnis.bewertete_artikel[0].status == ArtikelStatus.BEWERTET
    assert ergebnis.bewertete_artikel[0].relevanz_score.wert == 9
    assert ergebnis.verworfene_artikel == []


def test_non_relevant_artikel_is_discarded() -> None:
    artikel = _eingegangener_artikel("Unrelated gossip", "https://example.com/2")
    repository = FakeArtikelRepository([artikel])
    service = ScoringService(FakeLLMPort(scores_je_titel={"Unrelated gossip": 3}), repository)

    ergebnis = service.bewerte_und_filtere_alle()

    assert ergebnis.bewertete_artikel == []
    assert len(ergebnis.verworfene_artikel) == 1
    assert ergebnis.verworfene_artikel[0].status == ArtikelStatus.VERWORFEN


def test_llm_failure_for_one_artikel_does_not_block_the_others() -> None:
    failing = _eingegangener_artikel("Fails to score", "https://example.com/3")
    succeeding = _eingegangener_artikel("Scores fine", "https://example.com/4")
    repository = FakeArtikelRepository([failing, succeeding])
    service = ScoringService(
        FakeLLMPort(
            scores_je_titel={"Scores fine": 8},
            fehlerhafte_titel={"Fails to score": LLMNichtErreichbarError("down")},
        ),
        repository,
    )

    ergebnis = service.bewerte_und_filtere_alle()

    assert len(ergebnis.fehlgeschlagene_artikel) == 1
    assert ergebnis.fehlgeschlagene_artikel[0].titel == "Fails to score"
    assert len(ergebnis.bewertete_artikel) == 1
    assert ergebnis.bewertete_artikel[0].titel == "Scores fine"


def test_failed_artikel_remains_eingegangen_for_a_future_retry() -> None:
    artikel = _eingegangener_artikel("Fails to score", "https://example.com/5")
    repository = FakeArtikelRepository([artikel])
    service = ScoringService(
        FakeLLMPort(fehlerhafte_titel={"Fails to score": LLMAntwortUngueltigError("garbage")}),
        repository,
    )

    service.bewerte_und_filtere_alle()

    verbleibende = repository.lies_alle_mit_status(ArtikelStatus.EINGEGANGEN)
    assert len(verbleibende) == 1
    assert verbleibende[0].titel == "Fails to score"


class ReihenfolgeLLM:
    """Plays back scores and errors in order; repeats the last one."""

    def __init__(self, *antworten: int | Exception) -> None:
        self._antworten = list(antworten)
        self.aufrufe = 0

    def bewerte_relevanz(self, titel: str, beschreibung: str) -> int:
        self.aufrufe += 1
        antwort = self._antworten.pop(0) if len(self._antworten) > 1 else self._antworten[0]
        if isinstance(antwort, Exception):
            raise antwort
        return antwort


def _bewerte(llm: ReihenfolgeLLM, anzahl: int):
    artikel = [_eingegangener_artikel(str(i), f"https://example.com/{i}") for i in range(anzahl)]
    return ScoringService(llm, FakeArtikelRepository(artikel)).bewerte_und_filtere_alle()


def test_scoring_stops_after_five_consecutive_unreachable_errors() -> None:
    llm = ReihenfolgeLLM(LLMNichtErreichbarError("down"))
    ergebnis = _bewerte(llm, 20)
    assert llm.aufrufe == 5
    assert len(ergebnis.fehlgeschlagene_artikel) == 20
    assert ergebnis.llm_ausgefallen


def test_outage_at_the_very_end_of_the_run_is_reported() -> None:
    ergebnis = _bewerte(ReihenfolgeLLM(2, LLMNichtErreichbarError("down")), 6)
    assert len(ergebnis.fehlgeschlagene_artikel) == 5
    assert ergebnis.llm_ausgefallen


def test_success_resets_the_outage_counter() -> None:
    down = LLMNichtErreichbarError("down")
    llm = ReihenfolgeLLM(*[down] * 4, 8, *[down] * 4, 8)
    ergebnis = _bewerte(llm, 12)
    assert llm.aufrufe == 12
    assert len(ergebnis.bewertete_artikel) == 4
    assert len(ergebnis.fehlgeschlagene_artikel) == 8
    assert not ergebnis.llm_ausgefallen


def test_invalid_answers_do_not_count_as_an_outage() -> None:
    llm = ReihenfolgeLLM(LLMAntwortUngueltigError("garbage"))
    ergebnis = _bewerte(llm, 20)
    assert len(ergebnis.fehlgeschlagene_artikel) == 20
    assert llm.aufrufe == 20
    assert not ergebnis.llm_ausgefallen


def test_each_kind_of_scoring_failure_is_logged_once_with_its_cause(caplog) -> None:
    timeout, auth = LLMNichtErreichbarError("secret"), LLMNichtErreichbarError("secret")
    timeout.__cause__, auth.__cause__ = TimeoutError("secret"), PermissionError("secret")
    _bewerte(ReihenfolgeLLM(timeout, auth, 3, timeout, auth, LLMAntwortUngueltigError("secret")), 8)
    fehler = [r.getMessage() for r in caplog.records if "LLM" in r.getMessage()]
    assert len(fehler) == 3
    assert "TimeoutError" in fehler[0] and "PermissionError" in fehler[1]
    assert "secret" not in caplog.text


def test_critical_bsi_warnings_are_relevant_without_the_llm() -> None:
    def artikel(quelle: Quelle, titel: str) -> Artikel:
        return Artikel.eingegangen(quelle, f"https://example.com/{len(titel)}", titel, _NOW, _NOW)

    down = LLMNichtErreichbarError("down")
    andere = [artikel(Quelle.BSI, f"[NEU] [hoch] {'x' * i}") for i in range(1, 7)]
    andere.append(artikel(Quelle.HEISE, "Kommentar: [kritisch] betrachtet"))
    warnung = artikel(Quelle.BSI, "[UPDATE] [kritisch] Grafana: Mehrere Schwachstellen")
    repository = FakeArtikelRepository([*andere, warnung])
    llm = FakeLLMPort(fehlerhafte_titel={a.titel: down for a in andere})

    ergebnis = ScoringService(llm, repository).bewerte_und_filtere_alle()

    assert [(a.titel, a.relevanz_score.wert) for a in ergebnis.bewertete_artikel] == [(warnung.titel, 10)]
    assert ergebnis.fehlgeschlagene_artikel == andere
    assert ergebnis.llm_ausgefallen


def test_minor_bsi_advisories_are_discarded_without_the_llm() -> None:
    def artikel(quelle: Quelle, titel: str) -> Artikel:
        return Artikel.eingegangen(quelle, f"https://example.com/{titel}", titel, _NOW, _NOW)

    kleine = [artikel(Quelle.BSI, t) for t in ("[NEU] [mittel] A", "[UPDATE] [NIEDRIG] B")]
    andere = {
        artikel(Quelle.BSI, "[NEU] [hoch] C: Ausführung mittels D"): 8, artikel(Quelle.BSI, "[NEU] [UNGEPATCHT] D"): 7,
        artikel(Quelle.HEISE, "Kommentar: [mittel] betrachtet"): 9,
    }
    repository = FakeArtikelRepository([*kleine, *andere])
    # The fake fails for every title without a configured score.
    llm = FakeLLMPort(scores_je_titel={a.titel: score for a, score in andere.items()})

    ergebnis = ScoringService(llm, repository).bewerte_und_filtere_alle()

    assert [a.titel for a in ergebnis.bewertete_artikel] == [a.titel for a in andere]
    assert [a.titel for a in repository.lies_alle_mit_status(ArtikelStatus.VERWORFEN)] == [
        a.titel for a in kleine
    ]
    # They say nothing about whether the LLM evaluated any news.
    assert ergebnis.verworfene_artikel == []
