"""Parameter values: parameter files, and the table of what Tests declare.

A parameter file is YAML (JSON also reads)::

    bdq_parameters: 1
    parameters:
      bdqval:sourceAuthority: GBIF Backbone Taxonomy

Values apply to every selected Test that declares the Parameter, as ``--param`` does.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml
from bdq_qc.ffdq import Registry

from ..terms import TermResolver
from .events import WorkbenchError

VERSION = 1


def parameters_to_yaml(parameters: Mapping[str, str]) -> str:
    document = {"bdq_parameters": VERSION, "parameters": dict(sorted(parameters.items()))}
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)


def parameters_from_text(text: str, resolver: TermResolver | None = None) -> dict[str, str]:
    """Parse a parameter file's text; terms are canonicalized, values must be scalars."""
    resolver = resolver or TermResolver()
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise WorkbenchError(f"parameter file is not valid YAML: {error}") from None
    if not isinstance(document, dict) or "parameters" not in document:
        raise WorkbenchError("parameter file needs a 'parameters:' mapping of term: value")
    version = document.get("bdq_parameters", VERSION)
    if version != VERSION:
        raise WorkbenchError(f"parameter file version {version!r} is not supported")
    found = document["parameters"]
    if found is None:
        return {}
    if not isinstance(found, dict):
        raise WorkbenchError("'parameters' must be a mapping of term: value")
    out: dict[str, str] = {}
    for term, value in found.items():
        if isinstance(value, (dict, list)):
            raise WorkbenchError(f"parameter {term}: the value must be text, not a collection")
        try:
            out[resolver.resolve(str(term).strip())] = "" if value is None else str(value)
        except ValueError as error:
            raise WorkbenchError(f"parameter {term}: {error}") from None
    return out


def load_parameters(path: Path, resolver: TermResolver | None = None) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise WorkbenchError(f"cannot read parameter file: {error}") from None
    return parameters_from_text(text, resolver)


def save_parameters(parameters: Mapping[str, str], path: Path) -> None:
    path.write_text(parameters_to_yaml(parameters), encoding="utf-8", newline="\n")


def merge_parameters(*sources: Mapping[str, str]) -> dict[str, str]:
    """Later sources override earlier ones (a file, then ``--param``)."""
    merged: dict[str, str] = {}
    for source in sources:
        merged.update(source)
    return merged


@dataclass(frozen=True)
class ParameterRow:
    """One Parameter term, the Tests that declare it, their defaults and the value in force."""

    term: str
    tests: tuple[str, ...]
    defaults: Mapping[str, str | None]  # by Test label
    value: str | None = None  # None: each Test uses its own default


def parameter_table(
    registry: Registry,
    labels: Iterable[str] | None = None,
    values: Mapping[str, str] | None = None,
) -> list[ParameterRow]:
    """The Parameters declared by the Tests (default: every implemented Test), by term."""
    given = values or {}
    declared: dict[str, dict[str, str | None]] = {}
    for label in labels if labels is not None else registry.labels():
        for argument in registry.info(label).arguments:
            if argument.role == "Parameter":
                declared.setdefault(argument.term, {})[label] = argument.default
    return [
        ParameterRow(term, tuple(found), found, given.get(term))
        for term, found in sorted(declared.items())
    ]


def unknown_parameters(
    parameters: Mapping[str, str], registry: Registry, labels: Sequence[str] | None = None
) -> list[str]:
    """Parameter terms no selected Test declares (they are ignored by every Test)."""
    known = {row.term for row in parameter_table(registry, labels)}
    return sorted(t for t in parameters if t not in known)
