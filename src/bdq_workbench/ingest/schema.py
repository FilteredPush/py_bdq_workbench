"""The tables of a relational dataset and the relationships between them."""

import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import IO

from ..model import SourceRef
from .delimited import Dialect, iter_rows

ID_COLUMN = "id"  # internal names: a DwC-A id or coreid that is not also a term column
COREID_COLUMN = "coreid"


class RowType(Enum):
    """What a table holds, in the order tables are preferred as the grain."""

    OCCURRENCE = ("occurrence", "occurrences")
    TAXON = ("taxon", "taxa")
    EVENT = ("event", "events")
    OTHER = ()

    def __init__(self, *aliases: str) -> None:
        self.aliases = aliases

    @property
    def identifier(self) -> str:
        return {
            "OCCURRENCE": "dwc:occurrenceID",
            "TAXON": "dwc:taxonID",
            "EVENT": "dwc:eventID",
        }.get(self.name, "")


_DISCRIMINATING = {
    RowType.OCCURRENCE: {
        "occurrenceID",
        "basisOfRecord",
        "occurrenceStatus",
        "catalogNumber",
        "recordNumber",
        "recordedBy",
    },
    RowType.TAXON: {
        "taxonID",
        "acceptedNameUsageID",
        "parentNameUsageID",
        "taxonomicStatus",
        "nomenclaturalCode",
        "scientificNameID",
    },
    RowType.EVENT: {"eventID", "parentEventID", "samplingProtocol", "sampleSizeValue"},
}


def row_type_from_name(text: str) -> RowType:
    """The row type a row type IRI, resource name or file name suggests."""
    stem = re.split(r"[/#]", text.strip())[-1].lower()
    words = set(re.split(r"[^a-z]+", stem))
    for row_type in (RowType.OCCURRENCE, RowType.TAXON, RowType.EVENT):
        if words & set(row_type.aliases):
            return row_type
    return RowType.OTHER


def row_type_from_columns(columns: list[str]) -> RowType:
    """The row type most of the columns point to, if two or more do and it is not a tie."""
    present = {c.split(":", 1)[-1] for c in columns}
    scores = {rt: len(terms & present) for rt, terms in _DISCRIMINATING.items()}
    best = max(scores.values())
    leaders = [rt for rt, score in scores.items() if score == best]
    return leaders[0] if best >= 2 and len(leaders) == 1 else RowType.OTHER


RowStream = Callable[[], Iterator[tuple[SourceRef, list[str]]]]
RowItem = tuple[SourceRef, dict[str, str | None]]


@dataclass(frozen=True)
class Table:
    """One data table. ``columns`` are canonical terms in file order, ``""`` where unmapped."""

    name: str
    row_type: RowType
    evidence: str
    declared_core: bool
    files: tuple[str, ...]
    columns: tuple[str, ...]
    id_column: str
    link_column: str
    rows: RowStream = field(repr=False, compare=False)
    constants: Mapping[str, str] = field(default_factory=dict)
    null: str | None = None

    @property
    def term_columns(self) -> tuple[str, ...]:
        """The columns that are terms (not the internal ``id``/``coreid`` and not unmapped)."""
        internal = {ID_COLUMN, COREID_COLUMN}
        seen = dict.fromkeys(c for c in (*self.columns, *self.constants) if c and c not in internal)
        return tuple(seen)

    def items(self) -> Iterator[RowItem]:
        """Each data row as its source and a column-to-value mapping.

        A cell the row does not reach is left out, so it reads as absent; a constant
        column (a ``default`` in ``meta.xml``) is present in every row. A cell equal
        to the table's null sequence is absent too.
        """
        for source, cells in self.rows():
            values: dict[str, str | None] = dict(self.constants)
            for column, cell in zip(self.columns, cells, strict=False):
                if column:
                    values[column] = None if cell == self.null and self.null is not None else cell
            yield source, values

    def has_column(self, column: str) -> bool:
        return column in self.columns or column in self.constants

    def describe(self) -> str:
        core = ", declared core" if self.declared_core else ""
        return f"{self.name} [{self.row_type.name.lower()} ({self.evidence}){core}]"


@dataclass(frozen=True)
class Relationship:
    """``child`` rows refer to ``parent`` rows: ``child.child_columns == parent.parent_columns``."""

    child: str
    child_columns: tuple[str, ...]
    parent: str
    parent_columns: tuple[str, ...]
    declared: bool = True

    def describe(self) -> str:
        cols = ", ".join(self.child_columns)
        target = ", ".join(self.parent_columns)
        how = "" if self.declared else " (inferred)"
        return f"{self.child}({cols}) -> {self.parent}({target}){how}"


@dataclass(frozen=True)
class Schema:
    """The tables of a dataset, the relationships among them, and what was found on the way."""

    source: str
    format: str
    tables: tuple[Table, ...]
    relationships: tuple[Relationship, ...]
    notes: tuple[str, ...] = ()

    def table(self, name: str) -> Table:
        for table in self.tables:
            if table.name == name:
                return table
        lowered = [t for t in self.tables if t.name.lower() == name.lower()]
        if len(lowered) == 1:
            return lowered[0]
        raise KeyError(
            f"no table {name!r}; the tables are {', '.join(t.name for t in self.tables)}"
        )

    def find(self, requested: str) -> Table | None:
        """A table by name, name without extension, or row type (``occurrence``)."""
        wanted = requested.strip().lower()
        for table in self.tables:
            stem = table.name.rsplit(".", 1)[0].lower()
            if wanted in (table.name.lower(), stem):
                return table
        for table in self.tables:
            if table.row_type is not RowType.OTHER and table.row_type.name.lower() == wanted:
                return table
        return None

    def default_grain(self) -> Table:
        """The table most likely to be the one to test: occurrences first, then taxa, events."""
        order = list(RowType)
        return min(
            self.tables,
            key=lambda t: (
                order.index(t.row_type),
                not t.declared_core,
                self.tables.index(t),
            ),
        )

    def fingerprint(self) -> str:
        """A short hash of the table names, columns and relationships a view depends on."""
        shape = {
            "tables": sorted([t.name, sorted(t.term_columns)] for t in self.tables),
            "relationships": sorted(
                [r.child, list(r.child_columns), r.parent, list(r.parent_columns)]
                for r in self.relationships
            ),
        }
        text = json.dumps(shape, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def infer_relationships(
    tables: tuple[Table, ...], declared: list[Relationship]
) -> list[Relationship]:
    """Links the descriptor omits: a column named like another table's identifier column."""
    known = {(r.child, r.child_columns, r.parent, r.parent_columns) for r in declared}
    linked_columns = {(r.child, r.child_columns) for r in declared}
    found: list[Relationship] = []
    for target in tables:
        key = target.id_column or target.row_type.identifier
        if not key or not target.has_column(key):
            continue
        for source in tables:
            own = source.id_column or source.row_type.identifier
            if source is target or key == own or key not in source.columns:
                continue
            if (source.name, (key,)) in linked_columns:
                continue
            link = (source.name, (key,), target.name, (key,))
            if link not in known:
                known.add(link)
                found.append(Relationship(*link, declared=False))
    return found


def file_rows(
    open_member: Callable[[str], IO[bytes]],
    members: Sequence[str],
    names: Sequence[str],
    dialect: Dialect,
    header_lines: int,
) -> RowStream:
    """Stream the data rows of a table's files in order, after each file's header lines."""

    def opener(member: str) -> Callable[[], IO[bytes]]:
        return lambda: open_member(member)

    def stream() -> Iterator[tuple[SourceRef, list[str]]]:
        for member, name in zip(members, names, strict=True):
            rows = iter_rows(opener(member), name, dialect, skip_blank=True)
            for index, (line, cells) in enumerate(rows):
                if index >= header_lines:
                    yield SourceRef(name, line), cells

    return stream
