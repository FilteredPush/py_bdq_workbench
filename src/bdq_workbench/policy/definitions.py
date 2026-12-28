"""Use Cases and the Policies that include Tests, read from RDF.

The RDF is the ``bdquc.ttl`` and ``bdqtest.ttl`` of the pinned BDQ baseline,
packaged with the workbench, or files the user supplies. A Policy
(``bdqffdq:hasUseCase``) lists its Tests with ``bdqffdq:includedInPolicy``.
"""

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from rdflib import RDF, RDFS, Graph, Namespace

BDQFFDQ = Namespace("https://rs.tdwg.org/bdqffdq/terms/")
BDQTEST = "https://rs.tdwg.org/bdqtest/terms/"
_VERSION_DATE = re.compile(r"-\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class UseCase:
    iri: str  # the unversioned IRI, e.g. https://rs.tdwg.org/bdquc/terms/Alien-Species
    name: str  # the local name, e.g. Alien-Species
    label: str  # e.g. "Spatial-Temporal Patterns"


@dataclass(frozen=True)
class Policy:
    iri: str
    kind: str  # ValidationPolicy, IssuePolicy, AmendmentPolicy or MeasurementPolicy
    label: str
    use_case: str  # the Use Case IRI
    test_guids: tuple[str, ...]


def _scheme_free(iri: str) -> str:
    text = iri.strip()
    for prefix in ("https://", "http://"):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return text.rstrip("/")


def _unversioned(iri: str) -> str:
    """``…/terms/version/Name-2026-04-22`` becomes ``…/terms/Name``."""
    stripped = iri.replace("/terms/version/", "/terms/")
    return _VERSION_DATE.sub("", stripped) if stripped != iri else iri


class Definitions:
    """The Use Cases and Policies in a graph."""

    def __init__(self, graph: Graph) -> None:
        self.graph = graph
        self.use_cases = self._read_use_cases()
        self.policies = self._read_policies()

    def _read_use_cases(self) -> tuple[UseCase, ...]:
        found: dict[str, UseCase] = {}
        for subject in self.graph.subjects(RDF.type, BDQFFDQ.UseCase):
            iri = _unversioned(str(subject))
            name = iri.rsplit("/", 1)[-1]
            label = self.graph.value(subject, RDFS.label)
            found.setdefault(iri, UseCase(iri, name, str(label) if label else name))
        return tuple(sorted(found.values(), key=lambda u: u.name))

    def _read_policies(self) -> tuple[Policy, ...]:
        policies = []
        for subject, use_case in self.graph.subject_objects(BDQFFDQ.hasUseCase):
            kinds = [
                str(t).rsplit("/", 1)[-1]
                for t in self.graph.objects(subject, RDF.type)
                if str(t).endswith("Policy")
            ]
            if not kinds:
                continue
            guids = sorted(
                str(t).rsplit("/", 1)[-1].rsplit(":", 1)[-1]
                for t in self.graph.objects(subject, BDQFFDQ.includedInPolicy)
            )
            label = self.graph.value(subject, RDFS.label)
            policies.append(
                Policy(
                    str(subject),
                    kinds[0],
                    str(label) if label else str(subject),
                    _unversioned(str(use_case)),
                    tuple(guids),
                )
            )
        return tuple(sorted(policies, key=lambda p: (p.use_case, p.kind, p.iri)))

    def find_use_case(self, text: str) -> UseCase:
        """A Use Case by local name, label, or IRI (either scheme, versioned or not)."""
        wanted = text.strip().lower()
        wanted_iri = _scheme_free(_unversioned(text.strip())).lower()
        for use_case in self.use_cases:
            if (
                wanted
                in (
                    use_case.name.lower(),
                    use_case.label.lower(),
                    use_case.name.replace("_", " ").lower(),
                )
                or wanted_iri == _scheme_free(use_case.iri).lower()
            ):
                return use_case
        names = ", ".join(u.name for u in self.use_cases)
        raise KeyError(f"unknown Use Case {text!r}; known: {names}")

    def policies_for(self, use_case: UseCase) -> tuple[Policy, ...]:
        key = _scheme_free(use_case.iri)
        return tuple(p for p in self.policies if _scheme_free(p.use_case) == key)


def _packaged(name: str) -> str:
    return resources.files("bdq_workbench").joinpath(f"data/{name}").read_text("utf-8")


def packaged_provenance() -> dict[str, Any]:
    loaded = json.loads(_packaged("provenance.json"))
    assert isinstance(loaded, dict)
    return loaded


def load_definitions(files: Iterable[Path] | None = None) -> Definitions:
    """Definitions from the given Turtle/RDF files, else from the packaged baseline."""
    graph = Graph()
    paths: Sequence[Path] = tuple(files or ())
    if paths:
        for path in paths:
            graph.parse(str(path), format=_guess(path))
    else:
        for name in ("bdquc.ttl", "bdqtest.ttl"):
            graph.parse(data=_packaged(name), format="turtle")
    return Definitions(graph)


def _guess(path: Path) -> str:
    return {".rdf": "xml", ".xml": "xml", ".jsonld": "json-ld", ".json": "json-ld"}.get(
        path.suffix.lower(), "turtle"
    )


__all__ = ["Definitions", "Policy", "UseCase", "load_definitions", "packaged_provenance"]
