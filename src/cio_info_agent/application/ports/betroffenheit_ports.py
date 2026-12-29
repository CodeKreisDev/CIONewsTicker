"""Ports for comparing articles with the components of a scanned repository."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from cio_info_agent.domain.artikel.artikel import Artikel


class BestandNichtLesbarError(RuntimeError):
    """Raised when the repository could not be loaded or holds no known manifest."""


class ProduktdetailsNichtLesbarError(RuntimeError):
    """Raised when published details probably exist but cannot be loaded right now."""


@dataclass(frozen=True)
class Produkt:
    """A product that an article reports a problem for, as extracted by the LLM.

    The names are guesses of the LLM from the public article alone. The LLM never
    learns which components the repository uses.
    """

    name: str
    npm: tuple[str, ...] = ()
    docker: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    # Packages that only talk to the product; its versions say nothing about them.
    clients: tuple[str, ...] = ()
    bereiche: tuple[str, ...] = ()


@dataclass(frozen=True)
class Bestandteil:
    name: str
    version: str
    # False for a range or a floating tag, whose real version is unknown.
    exakt: bool


@dataclass(frozen=True)
class Bestand:
    """The components of the repository by the way they are obtained."""

    npm: tuple[Bestandteil, ...] = field(default=())
    docker: tuple[Bestandteil, ...] = field(default=())
    actions: tuple[Bestandteil, ...] = field(default=())


class RepositoryBestandPort(Protocol):
    """An opened, local copy of the repository."""

    def bestand(self) -> Bestand: ...

    def zaehle_erwaehnungen(self, begriff: str) -> int:
        """Return the number of source files that contain the term as a whole word."""
        ...


class RepositoryQuellePort(Protocol):
    name: str

    def __enter__(self) -> RepositoryBestandPort:
        """Load the current state.

        Raises:
            BestandNichtLesbarError: if that is not possible.
        """
        ...

    def __exit__(self, *args: object) -> None: ...


class ProduktdetailsPort(Protocol):
    def lies(self, artikel: Artikel) -> str:
        """Return published details about affected products; empty if there are none.

        Raises:
            ProduktdetailsNichtLesbarError: if a later attempt may succeed.
        """
        ...
