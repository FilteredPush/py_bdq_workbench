"""Opening an input path: a delimited file, a Darwin Core Archive or a Data Package."""

import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..model import Dataset
from ..terms import TermResolver
from .container import Container
from .datapackage import MANIFEST, read_datapackage
from .delimited import read_delimited
from .dwca import read_dwca
from .relational import (
    JoinPolicy,
    View,
    build_dataset,
    grain_view,
    joinable_tables,
    load_view,
    suggest_view,
)
from .schema import Schema

FORMAT_DELIMITED = "delimited"
FORMAT_DWCA = "dwca"
FORMAT_DATAPACKAGE = "datapackage"


@dataclass(frozen=True)
class OpenedInput:
    """The records to test and what is known about where they came from."""

    dataset: Dataset
    format: str
    schema: Schema | None = None
    view: View | None = None
    notes: tuple[str, ...] = ()


def detect_format(path: Path) -> str:
    """``datapackage`` for a ``datapackage.json``, a directory or zip holding one;
    ``dwca`` for a directory or zip file with or without ``meta.xml``; else ``delimited``."""
    if path.is_dir():
        if Container(path).find(MANIFEST) and not Container(path).find("meta.xml"):
            return FORMAT_DATAPACKAGE
        return FORMAT_DWCA
    if zipfile.is_zipfile(path):
        container = Container(path)
        if container.find(MANIFEST) and not container.find("meta.xml"):
            return FORMAT_DATAPACKAGE
        return FORMAT_DWCA
    if path.name.lower() == MANIFEST or path.suffix.lower() == ".json":
        return FORMAT_DATAPACKAGE
    return FORMAT_DELIMITED


def read_schema(path: Path, resolver: TermResolver | None = None) -> Schema:
    """The tables and relationships of an archive or package."""
    kind = detect_format(path)
    if kind == FORMAT_DELIMITED:
        raise ValueError(f"{path} is a single delimited file, not an archive or package")
    reader = read_datapackage if kind == FORMAT_DATAPACKAGE else read_dwca
    return reader(path, resolver)


def open_input(
    path: Path,
    resolver: TermResolver | None = None,
    *,
    table: str | None = None,
    view: Path | View | None = None,
    auto_view: bool = False,
    multi_policy: JoinPolicy = JoinPolicy.FIRST,
    policies: Mapping[str, JoinPolicy] | None = None,
) -> OpenedInput:
    """The records of any supported input.

    An archive or package is read as one table (``table``, else the most likely grain:
    occurrences, then taxa, then events) unless a ``view`` joins other tables, or
    ``auto_view`` suggests one that maps every term of the tables related to the
    grain, using ``multi_policy`` (or the table's entry in ``policies``) where a record
    has several related rows.
    Raises ``ValueError`` for input that cannot be read or a view that does not fit.
    """
    resolver = resolver or TermResolver()
    kind = detect_format(path)
    if kind == FORMAT_DELIMITED:
        if table or view or auto_view:
            raise ValueError("--table, --view and --auto-view apply to archives and packages only")
        return OpenedInput(read_delimited(path, resolver), kind)
    schema = read_schema(path, resolver)
    notes = list(schema.notes)
    chosen: View
    if view is not None:
        chosen = load_view(view, resolver) if isinstance(view, Path) else view
        if table and schema.find(table) is not schema.table(chosen.grain):
            raise ValueError(f"--table {table} is not the grain table {chosen.grain} of the view")
    else:
        grain = None
        if table:
            found = schema.find(table)
            if found is None:
                names = ", ".join(t.name for t in schema.tables)
                raise ValueError(f"no table {table!r} in {path.name}; the tables are {names}")
            grain = found
        grain = grain or schema.default_grain()
        if policies and not auto_view:
            raise ValueError("join policies by table apply to a suggested view: use --auto-view")
        if auto_view:
            joinable = {t.name.lower() for t in joinable_tables(schema, grain.name)}
            unknown = sorted(t for t in (policies or {}) if t.lower() not in joinable)
            if unknown:
                raise ValueError(f"join policy for tables not related to {grain.name}: {unknown}")
            chosen = suggest_view(schema, grain.name, multi_policy=multi_policy, policies=policies)
        else:
            chosen = grain_view(schema, grain.name)
            others = [t.name for t in joinable_tables(schema, grain.name)]
            if others:
                notes.append(
                    f"only {grain.name} was read; related tables ({', '.join(others)}) are not "
                    "joined (use --auto-view or --view)"
                )
            elif len(schema.tables) > 1:
                notes.append(f"only {grain.name} was read; the other tables are not related to it")
    dataset = build_dataset(schema, chosen, f"{path.name}:{chosen.grain}")
    return OpenedInput(dataset, kind, schema, chosen, tuple(notes) + dataset.notes)
