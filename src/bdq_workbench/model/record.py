"""Records and datasets.

Values are strings, empty strings or ``None``; the workbench never types them
(Tests parse inside themselves). A term absent from a record reads as ``None``.
"""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

from .filters import FilterSummary, RecordFilter


@dataclass(frozen=True)
class SourceRef:
    """Where a record came from: the data file and the line it starts on."""

    file: str
    line: int


@dataclass(frozen=True)
class SourceCell:
    """Where one value of a relational view came from: a table row and its column."""

    table: str
    source: SourceRef
    column: str


@dataclass(frozen=True)
class Record:
    """One record. ``number`` is its 1-based position in the input.

    In a relational view ``source`` is the grain row, ``origins`` names the rows that
    supplied the terms of the joined tables, and ``related`` is the joined row an
    ``EXPAND`` record was made for.
    """

    number: int
    values: Mapping[str, str | None]
    source: SourceRef | None = None
    origins: Mapping[str, tuple[SourceCell, ...]] = field(default_factory=dict, compare=False)
    related: SourceRef | None = None

    def get(self, term: str) -> str | None:
        return self.values.get(term)


@dataclass(frozen=True)
class Dataset:
    """A re-readable source of records with the terms their data provides."""

    name: str
    terms: tuple[str, ...]
    _open: Callable[[], Iterator[Record]] = field(repr=False)
    relational: bool = False
    notes: tuple[str, ...] = ()

    def records(self) -> Iterator[Record]:
        return self._open()

    def filtered(self, filters: tuple[RecordFilter, ...]) -> tuple["Dataset", FilterSummary]:
        """The dataset restricted by exact-match filters, and the counts."""
        total = sum(1 for _ in self.records())
        kept = sum(1 for record in self.records() if all(f.matches(record.values) for f in filters))
        unknown = tuple(f.term for f in filters if f.term not in self.terms)

        def open_filtered() -> Iterator[Record]:
            return (r for r in self.records() if all(f.matches(r.values) for f in filters))

        return (
            Dataset(self.name, self.terms, open_filtered, self.relational, self.notes),
            FilterSummary(total, kept, filters, unknown),
        )
