"""Exact-match record filters (applied before binding and execution)."""

from collections.abc import Mapping
from dataclasses import dataclass

from ..terms import TermResolver


@dataclass(frozen=True)
class RecordFilter:
    """Keep records whose value for ``term`` equals one of ``values`` exactly.

    Several filters combine with AND; the values of one filter with OR. A term
    absent from a record never matches, and an empty string matches only an
    empty-string value.
    """

    term: str
    values: tuple[str, ...]

    def matches(self, record: Mapping[str, str | None]) -> bool:
        value = record.get(self.term)
        return value is not None and value in self.values

    @classmethod
    def parse(cls, text: str, resolver: TermResolver | None = None) -> "RecordFilter":
        """Parse ``term=value`` or ``term=value1|value2``; a resolver canonicalizes the term."""
        term, equals, values = text.partition("=")
        if not equals or not term.strip():
            raise ValueError(f"Filter must be term=value[|value...], not [{text}]")
        name = term.strip()
        return cls(resolver.resolve(name) if resolver else name, tuple(values.split("|")))


@dataclass(frozen=True)
class FilterSummary:
    """Counts reported with every filtered run."""

    total: int
    kept: int
    filters: tuple[RecordFilter, ...]
    unknown_terms: tuple[str, ...] = ()
