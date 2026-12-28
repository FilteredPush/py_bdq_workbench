"""Record-filter and dataset-view builders: what a GUI's builder panes need, without a GUI."""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from ..ingest import (
    JoinPolicy,
    RelationStats,
    Schema,
    View,
    build_dataset,
    relation_stats,
    save_view,
    suggest_view,
    view_to_yaml,
)
from ..ingest.relational import Join, TermMapping, check_view, join_key, joinable_tables
from ..model import Dataset, FilterSummary, Record, RecordFilter
from ..terms import TermResolver
from .events import WorkbenchError


def parse_filters(
    items: Iterable[str], resolver: TermResolver | None = None
) -> tuple[RecordFilter, ...]:
    """``term=value|value`` texts as filters; a malformed one raises ``WorkbenchError``."""
    try:
        return tuple(RecordFilter.parse(item, resolver) for item in items)
    except ValueError as error:
        raise WorkbenchError(str(error)) from None


def filter_text(record_filter: RecordFilter) -> str:
    """The ``term=value|value`` form of a filter (what ``--filter`` takes)."""
    return f"{record_filter.term}={'|'.join(record_filter.values)}"


def apply_filters(
    dataset: Dataset, filters: Sequence[RecordFilter]
) -> tuple[Dataset, FilterSummary]:
    """The dataset restricted by the filters, with the counts and terms not in the data."""
    return dataset.filtered(tuple(filters))


def distinct_values(
    dataset: Dataset, term: str, limit: int = 50, scan: int | None = None
) -> list[tuple[str, int]]:
    """The most frequent values of a term, with counts, to offer as filter choices.

    Absent values are left out. ``scan`` limits how many records are read.
    """
    counts: Counter[str] = Counter()
    for record in islice(dataset.records(), scan):
        value = record.get(term)
        if value is not None:
            counts[value] += 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]


class FilterBuilder:
    """An editable list of exact-match filters over a dataset's terms."""

    def __init__(self, terms: Iterable[str], resolver: TermResolver | None = None) -> None:
        self.terms = tuple(terms)
        self.resolver = resolver or TermResolver(self.terms)
        self._filters: list[RecordFilter] = []

    @property
    def filters(self) -> tuple[RecordFilter, ...]:
        return tuple(self._filters)

    def add(self, term: str, values: Iterable[str]) -> RecordFilter:
        """Add (or replace the filter of the same term); the term may be a bare local name."""
        chosen = tuple(values)
        if not chosen:
            raise WorkbenchError("a filter needs at least one value")
        added = RecordFilter(self.resolver.resolve(term), chosen)
        self._filters = [f for f in self._filters if f.term != added.term]
        self._filters.append(added)
        return added

    def add_text(self, text: str) -> RecordFilter:
        found = parse_filters([text], self.resolver)[0]
        return self.add(found.term, found.values)

    def remove(self, term: str) -> None:
        resolved = self.resolver.resolve(term)
        self._filters = [f for f in self._filters if f.term != resolved]

    def clear(self) -> None:
        self._filters.clear()

    def unknown_terms(self) -> tuple[str, ...]:
        return tuple(f.term for f in self._filters if f.term not in self.terms)

    def texts(self) -> list[str]:
        return [filter_text(f) for f in self._filters]

    def apply(self, dataset: Dataset) -> tuple[Dataset, FilterSummary]:
        return apply_filters(dataset, self._filters)

    def count(self, dataset: Dataset) -> FilterSummary:
        """How many records the filters keep (reads the data)."""
        return self.apply(dataset)[1]


@dataclass(frozen=True)
class TableOutline:
    """One table of an archive or package as a schema pane shows it."""

    name: str
    row_type: str
    declared_core: bool
    terms: tuple[str, ...]
    joinable: bool  # has a relationship to the grain table


def schema_outline(schema: Schema, grain: str | None = None) -> list[TableOutline]:
    """The tables, their terms and whether each can be joined to the grain table."""
    chosen = schema.table(grain) if grain else schema.default_grain()
    joinable = {t.name for t in joinable_tables(schema, chosen.name)}
    return [
        TableOutline(
            t.name, t.row_type.name.lower(), t.declared_core, t.term_columns, t.name in joinable
        )
        for t in schema.tables
    ]


class ViewBuilder:
    """An editable dataset view: a grain table, joined tables with policies, mapped terms.

    ``view()`` checks the result against the schema, so a view that cannot be used is
    reported before it is run. Related-row counts (``stats``) read the data once.
    """

    def __init__(self, schema: Schema, grain: str | None = None) -> None:
        self.schema = schema
        self.grain = schema.table(grain).name if grain else schema.default_grain().name
        self._joins: dict[str, JoinPolicy] = {}
        self._mappings: dict[str, tuple[str, str]] = {}  # term -> (table, column)
        self._stats: dict[str, RelationStats] | None = None
        self._map_all(self.grain)

    @classmethod
    def from_view(cls, schema: Schema, view: View) -> "ViewBuilder":
        builder = cls(schema, view.grain)
        builder._joins = {j.table: j.policy for j in view.joins}
        builder._mappings = {m.term: (m.table, m.column) for m in view.mappings}
        return builder

    def _map_all(self, table_name: str) -> None:
        for column in self.schema.table(table_name).term_columns:
            self._mappings.setdefault(column, (table_name, column))

    def joinable(self) -> list[str]:
        """The tables that can be joined to the grain table."""
        return [t.name for t in joinable_tables(self.schema, self.grain)]

    def set_grain(self, grain: str) -> None:
        """Change the grain table; joins and mappings start over."""
        self.grain = self.schema.table(grain).name
        self._joins.clear()
        self._mappings.clear()
        self._stats = None
        self._map_all(self.grain)

    def stats(self) -> dict[str, RelationStats]:
        if self._stats is None:
            self._stats = relation_stats(self.schema, self.grain)
        return self._stats

    def join(
        self, table: str, policy: JoinPolicy = JoinPolicy.FIRST, map_terms: bool = True
    ) -> None:
        """Join a related table (optionally mapping all its terms not yet mapped)."""
        name = self.schema.table(table).name
        if join_key(self.schema, self.grain, name) is None:
            raise WorkbenchError(f"no relationship joins {name} to {self.grain}")
        self._joins[name] = policy
        if map_terms:
            self._map_all(name)

    def unjoin(self, table: str) -> None:
        name = self.schema.table(table).name
        self._joins.pop(name, None)
        self._mappings = {t: m for t, m in self._mappings.items() if m[0] != name}

    def map_term(self, term: str, table: str, column: str | None = None) -> None:
        self._mappings[term] = (self.schema.table(table).name, column or term)

    def unmap_term(self, term: str) -> None:
        self._mappings.pop(term, None)

    def suggest(
        self,
        terms: Sequence[str] | None = None,
        multi_policy: JoinPolicy = JoinPolicy.ERROR,
        policies: Mapping[str, JoinPolicy] | None = None,
    ) -> None:
        """Replace the joins and mappings with the suggested view for the grain table."""
        found = suggest_view(
            self.schema,
            self.grain,
            terms=terms,
            multi_policy=multi_policy,
            policies=policies,
            stats=self.stats(),
        )
        self._joins = {j.table: j.policy for j in found.joins}
        self._mappings = {m.term: (m.table, m.column) for m in found.mappings}

    def policy_choices(self) -> dict[str, JoinPolicy]:
        return dict(self._joins)

    def mapped_terms(self) -> tuple[str, ...]:
        return tuple(self._mappings)

    def view(self) -> View:
        found = View(
            self.grain,
            tuple(Join(t, p) for t, p in self._joins.items()),
            tuple(TermMapping(term, t, c) for term, (t, c) in self._mappings.items()),
            self.schema.fingerprint(),
        )
        try:
            check_view(self.schema, found)
        except ValueError as error:
            raise WorkbenchError(str(error)) from None
        return found

    def problems(self) -> list[str]:
        """What stops the view being used, or an empty list."""
        try:
            self.view()
        except WorkbenchError as error:
            return [str(error)]
        return []

    def dataset(self) -> Dataset:
        """The dataset the view describes (joined tables are read into memory)."""
        try:
            return build_dataset(self.schema, self.view())
        except WorkbenchError:
            raise
        except ValueError as error:
            raise WorkbenchError(str(error)) from None

    def preview(self, limit: int = 20) -> list[Record]:
        """The first records of the flattened view."""
        return list(islice(self.dataset().records(), limit))

    def to_yaml(self) -> str:
        return view_to_yaml(self.view())

    def save(self, path: Path) -> None:
        save_view(self.view(), path)
