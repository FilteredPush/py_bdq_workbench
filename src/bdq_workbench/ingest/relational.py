"""Dataset views: one grain table plus related rows joined by explicit policies.

A view names the grain table (each of its rows is a record to test), the joins to
other tables, a policy for the case of more than one related row, and the mapping
of each output term to a column of one of the tables. Values are copied as the
strings they are. A view can be suggested from a dataset's schema, saved as YAML,
reloaded, and refused when the dataset it is applied to has another shape.
"""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from ..model import Dataset, Record, SourceCell, SourceRef
from ..terms import TermResolver
from .schema import Relationship, Schema, Table

VIEW_FORMAT = 1
AGGREGATE_SEPARATOR = " | "
_MAX_LISTED = 3

Key = tuple[str | None, ...]
Row = tuple[SourceRef, dict[str, str | None]]


class JoinPolicy(Enum):
    """What to do when a grain row has more than one related row in a joined table."""

    ERROR = "error"
    FIRST = "first"
    LAST = "last"
    AGGREGATE = "aggregate"
    REJECT = "reject"
    EXPAND = "expand"

    @property
    def description(self) -> str:
        return {
            "ERROR": "stop when a record has more than one related row",
            "FIRST": "use the first related row in file order",
            "LAST": "use the last related row in file order",
            "AGGREGATE": f"join the values of all related rows with '{AGGREGATE_SEPARATOR}'",
            "REJECT": "leave the terms empty when a record has more than one related row",
            "EXPAND": "one record per related row, with the grain row's terms alongside",
        }[self.name]


class JoinPolicyError(ValueError):
    """A view needs an explicit policy for rows the data has more than one of."""


@dataclass(frozen=True)
class Join:
    table: str
    policy: JoinPolicy


@dataclass(frozen=True)
class TermMapping:
    term: str
    table: str
    column: str


@dataclass(frozen=True)
class View:
    grain: str
    joins: tuple[Join, ...] = ()
    mappings: tuple[TermMapping, ...] = ()
    fingerprint: str = ""

    def policy_for(self, table: str) -> JoinPolicy | None:
        return next((j.policy for j in self.joins if j.table == table), None)

    def describe(self) -> str:
        joins = ", ".join(f"{j.table} ({j.policy.value})" for j in self.joins) or "none"
        return f"grain {self.grain}; joins: {joins}; {len(self.mappings)} mapped terms"


@dataclass(frozen=True)
class JoinKey:
    """How a joined table's rows match a grain row: equal values in these columns."""

    grain_columns: tuple[str, ...]
    other_columns: tuple[str, ...]
    relationship: Relationship


@dataclass(frozen=True)
class RelationStats:
    """How many rows of a joined table the grain's rows have."""

    table: str
    grain_rows: int
    without: int
    with_many: int
    most: int


def join_key(schema: Schema, grain: str, other: str) -> JoinKey | None:
    """The first relationship, declared ones before inferred, between two tables."""
    for relationship in sorted(schema.relationships, key=lambda r: not r.declared):
        if relationship.child == relationship.parent:
            continue
        if relationship.child == grain and relationship.parent == other:
            return JoinKey(relationship.child_columns, relationship.parent_columns, relationship)
        if relationship.parent == grain and relationship.child == other:
            return JoinKey(relationship.parent_columns, relationship.child_columns, relationship)
    return None


def joinable_tables(schema: Schema, grain: str) -> list[Table]:
    """The tables with a relationship to the grain table, in schema order."""
    return [t for t in schema.tables if t.name != grain and join_key(schema, grain, t.name)]


def _key(values: Mapping[str, str | None], columns: Sequence[str]) -> Key | None:
    key = tuple(values.get(c) for c in columns)
    return None if any(v is None or v == "" for v in key) else key


def relation_stats(schema: Schema, grain: str) -> dict[str, RelationStats]:
    """Count related rows per grain row for every joinable table (reads the files)."""
    table = schema.table(grain)
    found: dict[str, RelationStats] = {}
    for other in joinable_tables(schema, table.name):
        link = join_key(schema, table.name, other.name)
        assert link is not None
        counts: Counter[Key] = Counter()
        for _, values in other.items():
            key = _key(values, link.other_columns)
            if key:
                counts[key] += 1
        total = without = many = most = 0
        for _, values in table.items():
            total += 1
            n = counts.get(_key(values, link.grain_columns) or (), 0)
            without += n == 0
            many += n > 1
            most = max(most, n)
        found[other.name] = RelationStats(other.name, total, without, many, most)
    return found


def grain_view(schema: Schema, grain: str) -> View:
    """The view of one table alone: every term it has, no joins."""
    table = schema.table(grain)
    mappings = tuple(TermMapping(c, table.name, c) for c in table.term_columns)
    return View(table.name, (), mappings, schema.fingerprint())


def suggest_view(
    schema: Schema,
    grain: str | None = None,
    *,
    terms: Sequence[str] | None = None,
    multi_policy: JoinPolicy = JoinPolicy.ERROR,
    policies: Mapping[str, JoinPolicy] | None = None,
    stats: Mapping[str, RelationStats] | None = None,
) -> View:
    """A view mapping every term of the grain table and of the tables joined to it.

    Joins are ``FIRST`` where no grain row has more than one related row (the choice
    then makes no difference) and ``multi_policy`` where some do, so the view stops
    on such data until the policy is chosen. ``policies`` overrides per table. With
    ``terms``, only those terms are mapped, from the grain table where it has them.
    The data are read to count related rows unless ``stats`` is given.
    """
    table = schema.table(grain) if grain else schema.default_grain()
    chosen = {name.lower(): p for name, p in (policies or {}).items()}
    candidates = joinable_tables(schema, table.name)
    counts = dict(stats) if stats is not None else relation_stats(schema, table.name)
    wanted = list(dict.fromkeys(terms)) if terms is not None else None
    mappings: list[TermMapping] = []
    mapped: set[str] = set()

    def map_from(source: Table) -> bool:
        added = False
        for column in source.term_columns:
            if column in mapped or (wanted is not None and column not in wanted):
                continue
            mapped.add(column)
            mappings.append(TermMapping(column, source.name, column))
            added = True
        return added

    map_from(table)
    joins: list[Join] = []
    for other in candidates:
        if not map_from(other):
            continue
        found = counts.get(other.name)
        default = JoinPolicy.FIRST if found is not None and found.with_many == 0 else multi_policy
        joins.append(Join(other.name, chosen.get(other.name.lower(), default)))
    return View(table.name, tuple(joins), tuple(mappings), schema.fingerprint())


def check_view(schema: Schema, view: View) -> None:
    """Raise ``ValueError`` naming everything in the view the dataset cannot satisfy."""
    problems: list[str] = []
    if view.fingerprint and view.fingerprint != schema.fingerprint():
        problems.append(
            "the view was made for a dataset with other tables, columns or relationships "
            f"(fingerprint {view.fingerprint}, this dataset {schema.fingerprint()}); "
            "suggest a new view or delete the fingerprint line to apply it anyway"
        )
    tables = {t.name: t for t in schema.tables}
    if view.grain not in tables:
        problems.append(f"grain table {view.grain} is not in the dataset")
    else:
        seen: set[str] = set()
        for join in view.joins:
            if join.table in seen:
                problems.append(f"table {join.table} is joined twice")
            seen.add(join.table)
            if join.table not in tables:
                problems.append(f"joined table {join.table} is not in the dataset")
            elif join_key(schema, view.grain, join.table) is None:
                problems.append(f"no relationship joins {join.table} to {view.grain}")
        if sum(j.policy is JoinPolicy.EXPAND for j in view.joins) > 1:
            problems.append("only one joined table can be expanded into records")
        for m in view.mappings:
            if m.table not in tables:
                problems.append(f"{m.term}: table {m.table} is not in the dataset")
            elif not tables[m.table].has_column(m.column):
                problems.append(f"{m.term}: {m.table} has no column {m.column}")
            elif m.table != view.grain and m.table not in seen:
                problems.append(f"{m.term}: table {m.table} is mapped but not joined")
    if not view.mappings:
        problems.append("the view maps no terms")
    if problems:
        raise ValueError("dataset view cannot be used: " + "; ".join(problems))


@dataclass
class _Plan:
    join: Join
    key: JoinKey
    mappings: list[TermMapping]
    rows: dict[Key, list[Row]]


def build_dataset(schema: Schema, view: View, name: str | None = None) -> Dataset:
    """A dataset of one record per grain row (per related row for an ``EXPAND`` join).

    The joined tables are read into memory, only the key and mapped columns, when
    this is called; the grain table is streamed each time the records are read.
    Raises ``JoinPolicyError`` for an ``ERROR`` join where some record has more
    than one related row.
    """
    check_view(schema, view)
    grain = schema.table(view.grain)
    terms: dict[str, TermMapping] = {}
    notes: list[str] = []
    for m in view.mappings:
        if m.term in terms:
            notes.append(
                f"{m.term} is mapped from {terms[m.term].table} and {m.table}; using the first"
            )
        else:
            terms[m.term] = m
    grain_maps = [m for m in terms.values() if m.table == grain.name]
    plans: list[_Plan] = []
    for join in view.joins:
        maps = [m for m in terms.values() if m.table == join.table]
        link = join_key(schema, grain.name, join.table)
        if not maps or link is None:
            continue
        needed = {m.column for m in maps} | set(link.other_columns)
        rows: dict[Key, list[Row]] = {}
        for source, values in schema.table(join.table).items():
            key = _key(values, link.other_columns)
            if key is not None:
                rows.setdefault(key, []).append(
                    (source, {c: v for c, v in values.items() if c in needed})
                )
        plans.append(_Plan(join, link, maps, rows))

    def related(plan: _Plan, values: Mapping[str, str | None]) -> list[Row]:
        key = _key(values, plan.key.grain_columns)
        return plan.rows.get(key, []) if key is not None else []

    if plans:
        _check_cardinality(grain, plans, related, notes)

    expand = next((p for p in plans if p.join.policy is JoinPolicy.EXPAND), None)

    def open_records() -> Iterator[Record]:
        number = 0
        for source, values in grain.items():
            base: dict[str, str | None] = {m.term: values.get(m.column) for m in grain_maps}
            origins: dict[str, tuple[SourceCell, ...]] = {}
            for plan in plans:
                if plan is expand:
                    continue
                rows = related(plan, values)
                _fill(plan, rows, base, origins)
            if expand is None:
                number += 1
                yield Record(number, base, source, origins)
                continue
            matches: list[Row | None] = list(related(expand, values)) or [None]
            for row in matches:
                number += 1
                record = dict(base)
                cells = dict(origins)
                if row is None:
                    record.update({m.term: None for m in expand.mappings})
                else:
                    _fill(expand, [row], record, cells)
                yield Record(number, record, source, cells, row[0] if row else None)

    return Dataset(name or grain.name, tuple(terms), open_records, bool(plans), tuple(notes))


def _fill(
    plan: _Plan,
    rows: list[Row],
    into: dict[str, str | None],
    origins: dict[str, tuple[SourceCell, ...]],
) -> None:
    policy = plan.join.policy
    if policy is JoinPolicy.REJECT and len(rows) > 1:
        for m in plan.mappings:
            into[m.term] = ""
        return
    for m in plan.mappings:
        if not rows:
            into[m.term] = None
        elif policy is JoinPolicy.AGGREGATE:
            used = [(s, v) for s, r in rows if (v := r.get(m.column))]
            into[m.term] = AGGREGATE_SEPARATOR.join(v for _, v in used)
            origins[m.term] = tuple(SourceCell(plan.join.table, s, m.column) for s, _ in used)
        else:
            source, row = rows[-1] if policy is JoinPolicy.LAST else rows[0]
            into[m.term] = row.get(m.column)
            origins[m.term] = (SourceCell(plan.join.table, source, m.column),)


def _check_cardinality(grain: Table, plans: list[_Plan], related: Any, notes: list[str]) -> None:
    total = 0
    without = Counter[str]()
    many: dict[str, list[SourceRef]] = {p.join.table: [] for p in plans}
    many_count = Counter[str]()
    for source, values in grain.items():
        total += 1
        for plan in plans:
            n = len(related(plan, values))
            table = plan.join.table
            if n == 0:
                without[table] += 1
            elif n > 1:
                many_count[table] += 1
                if len(many[table]) < _MAX_LISTED:
                    many[table].append(source)
    for plan in plans:
        table, policy = plan.join.table, plan.join.policy
        if without[table]:
            notes.append(
                f"{without[table]} of {total} {grain.name} rows have no related row in {table}"
            )
        if not many_count[table]:
            continue
        where = ", ".join(f"{s.file} line {s.line}" for s in many[table])
        if policy is JoinPolicy.ERROR:
            raise JoinPolicyError(
                f"{many_count[table]} of {total} {grain.name} rows have several rows in {table} "
                f"(for example {where}); choose a join policy for {table}: "
                + ", ".join(p.value for p in JoinPolicy if p is not JoinPolicy.ERROR)
            )
        notes.append(
            f"{many_count[table]} of {total} {grain.name} rows have more than one row in {table}; "
            f"policy {policy.value}: {policy.description}"
        )


def view_to_yaml(view: View) -> str:
    """The view as YAML for saving and editing; terms are canonical (``dwc:eventDate``)."""
    document = {
        "bdq_dataset_view": VIEW_FORMAT,
        "grain": view.grain,
        "fingerprint": view.fingerprint,
        "joins": [{"table": j.table, "policy": j.policy.value} for j in view.joins],
        "mappings": [{"term": m.term, "table": m.table, "column": m.column} for m in view.mappings],
    }
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)


def view_from_yaml(text: str, resolver: TermResolver | None = None) -> View:
    """Parse a saved view; raises ``ValueError`` saying what is wrong with it."""
    resolver = resolver or TermResolver()
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError(f"dataset view is not valid YAML: {error}") from error
    if not isinstance(document, dict) or document.get("bdq_dataset_view") != VIEW_FORMAT:
        raise ValueError(f"not a dataset view: expected 'bdq_dataset_view: {VIEW_FORMAT}'")
    grain = document.get("grain")
    if not isinstance(grain, str) or not grain:
        raise ValueError("dataset view has no grain table")
    joins: list[Join] = []
    for item in document.get("joins") or []:
        try:
            joins.append(Join(str(item["table"]), JoinPolicy(str(item["policy"]).lower())))
        except (KeyError, TypeError, ValueError):
            raise ValueError(
                f"bad join {item!r}: needs a table and a policy of "
                + ", ".join(p.value for p in JoinPolicy)
            ) from None
    mappings: list[TermMapping] = []
    for item in document.get("mappings") or []:
        try:
            table, column = str(item["table"]), str(item["column"])
            term = str(item.get("term") or column)
        except (KeyError, TypeError, AttributeError):
            raise ValueError(f"bad mapping {item!r}: needs a table and a column") from None
        mappings.append(TermMapping(resolver.resolve(term), table, resolver.resolve(column)))
    return View(grain, tuple(joins), tuple(mappings), str(document.get("fingerprint") or ""))


def load_view(path: Path, resolver: TermResolver | None = None) -> View:
    return view_from_yaml(path.read_text(encoding="utf-8"), resolver)


def save_view(view: View, path: Path) -> None:
    path.write_text(view_to_yaml(view), encoding="utf-8", newline="\n")
