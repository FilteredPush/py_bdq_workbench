"""Binding a Test's declared arguments to the terms a dataset provides.

A binding depends only on the Test's declaration, the dataset's terms and the
Parameter values, never on record values; that is what makes grouping by the
tuple of declared inputs valid later.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum

from bdq_qc.ffdq import TestInfo

from ..terms import TermResolver


class BindingStatus(str, Enum):
    BOUND = "BOUND"  # every Acted Upon and Consulted term is in the data
    PARTIAL = "PARTIAL"  # some are missing and read as absent
    UNBOUND = "UNBOUND"  # none are in the data


@dataclass(frozen=True)
class Binding:
    info: TestInfo
    parameters: Mapping[str, str]
    status: BindingStatus
    missing_terms: tuple[str, ...] = ()
    unset_parameters: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return self.info.label

    @property
    def input_terms(self) -> tuple[str, ...]:
        return tuple(a.term for a in self.info.arguments if a.role != "Parameter")

    def diagnostics(self) -> list[str]:
        notes = [f"term {t} is not in the data" for t in self.missing_terms]
        notes += [f"parameter {p} not set, using the default" for p in self.unset_parameters]
        return notes


def parse_parameters(items: Iterable[str], resolver: TermResolver | None = None) -> dict[str, str]:
    """Parse ``term=value`` items (``bdqval:sourceAuthority=...``) into a mapping."""
    resolver = resolver or TermResolver()
    out: dict[str, str] = {}
    for item in items:
        term, separator, value = item.partition("=")
        if not separator or not term.strip():
            raise ValueError(f"a parameter must be term=value, not {item!r}")
        out[resolver.resolve(term.strip())] = value
    return out


def is_counting_measure(info: TestInfo) -> bool:
    """A SingleRecord Measure that counts the Responses of the Tests run on one record.

    Other SingleRecord Measures (for example a duration) read data terms like a Test.
    """
    return (
        info.kind == "Measure"
        and info.resource_type == "SingleRecord"
        and any(a.role == "ActedUpon" and a.term.startswith("bdqval:All") for a in info.arguments)
    )


def bind_test(
    info: TestInfo, dataset_terms: Iterable[str], parameters: Mapping[str, str] | None = None
) -> Binding:
    available = set(dataset_terms)
    given = dict(parameters or {})
    inputs = [a for a in info.arguments if a.role != "Parameter"]
    if is_counting_measure(info):
        inputs = []  # a counting Measure reads the record's Responses, not data terms
    missing = tuple(a.term for a in inputs if a.term not in available)
    if not missing:
        status = BindingStatus.BOUND
    elif len(missing) == len(inputs):
        status = BindingStatus.UNBOUND
    else:
        status = BindingStatus.PARTIAL
    declared = [a for a in info.arguments if a.role == "Parameter"]
    unset = tuple(a.term for a in declared if a.term not in given)
    return Binding(
        info,
        {a.term: given[a.term] for a in declared if a.term in given},
        status,
        missing,
        unset,
    )


@dataclass(frozen=True)
class Unable:
    """A selected Test that cannot run; each record gets an ``UNABLE_TO_RUN`` Response."""

    label: str
    guid: str
    version: str
    kind: str
    reason: str
