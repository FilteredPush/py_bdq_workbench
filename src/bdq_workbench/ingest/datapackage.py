"""Data Packages: ``datapackage.json`` resources, their dialects, schemas and foreign keys.

Resources are delimited files inside the package (a directory or a zip file).
Inline data and remote files are not read; a remote table schema is skipped and the
column names come from the header row. Links the descriptor omits are inferred from
columns named like another table's identifier (see ``infer_relationships``).
"""

import json
from pathlib import Path, PurePosixPath
from typing import Any

from ..terms import TermResolver
from .container import Container
from .delimited import Dialect, iter_rows
from .schema import (
    Relationship,
    RowType,
    Schema,
    Table,
    file_rows,
    infer_relationships,
    row_type_from_columns,
    row_type_from_name,
)

MANIFEST = "datapackage.json"


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _char(value: Any, default: str | None) -> str | None:
    if value is None:
        return default
    if not isinstance(value, str) or len(value) > 1:
        raise ValueError(f"dialect character {value!r} must be at most one character")
    return value or None


def _json(container: Container, member: str) -> Any:
    try:
        return json.loads(container.read(member).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{member} is not valid JSON: {error}") from error


def _referenced(
    container: Container, base: str, value: Any, notes: list[str], what: str
) -> dict[str, Any]:
    """An object given inline or as the path of a JSON file in the package."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        if "://" in value:
            notes.append(f"{what} {value} is remote and was not read")
            return {}
        loaded = _json(container, container.resolve(base, value))
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _dialect(
    resource: dict[str, Any], hint: str, container: Container, base: str, notes: list[str]
) -> tuple[Dialect, int, str | None]:
    spec = _referenced(container, base, resource.get("dialect"), notes, "dialect")
    csv_spec = spec["csv"] if isinstance(spec.get("csv"), dict) else {}
    merged = {**spec, **csv_spec}
    tab = hint.lower().endswith((".tsv", ".tab")) or resource.get("format") == "tsv"
    delimiter = merged.get("delimiter") or ("\t" if tab else ",")
    if len(delimiter) != 1:
        raise ValueError(f"dialect delimiter {delimiter!r} must be one character")
    escape = _char(merged.get("escapeChar"), None)
    header_rows = merged.get("headerRows")
    if merged.get("header") is False or header_rows is False:
        header = 0
    elif isinstance(header_rows, list):
        header = len(header_rows)
    else:
        header = 1
    dialect = Dialect(
        delimiter=delimiter,
        quotechar=_char(merged.get("quoteChar"), '"'),
        escapechar=escape,
        doublequote=bool(merged.get("doubleQuote", True)) and escape is None,
        skipinitialspace=bool(merged.get("skipInitialSpace", False)),
        commentchar=_char(merged.get("commentChar"), None),
        encoding=str(resource.get("encoding") or "utf-8"),
    )
    null = merged.get("nullSequence")
    return dialect, header, null if isinstance(null, str) else None


def _field_names(schema: dict[str, Any]) -> list[str]:
    names = [f.get("name") for f in schema.get("fields", []) if isinstance(f, dict)]
    if not names or not all(isinstance(n, str) and n.strip() for n in names):
        return []
    return [str(n).strip() for n in names]


def _table(
    resource: dict[str, Any],
    index: int,
    container: Container,
    base: str,
    resolver: TermResolver,
    notes: list[str],
) -> tuple[Table, dict[str, Any]] | None:
    name = str(resource.get("name") or f"resource{index + 1}")
    if "data" in resource and "path" not in resource:
        notes.append(f"resource {name} has inline data, which is not read")
        return None
    paths = _as_list(resource.get("path"))
    if not paths:
        notes.append(f"resource {name} has no path")
        return None
    if any("://" in p for p in paths):
        notes.append(f"resource {name} is remote and was not read")
        return None
    members = [container.resolve(base, p) for p in paths]
    dialect, header_lines, null = _dialect(resource, paths[0], container, base, notes)
    schema = _referenced(container, base, resource.get("schema"), notes, f"schema of {name}")

    declared = _field_names(schema)
    if declared:
        columns = tuple(resolver.resolve(n) for n in declared)
    else:
        if header_lines < 1:
            raise ValueError(
                f"resource {name} has neither a schema nor a header row naming its columns"
            )
        first = next(
            (
                cells
                for _, cells in iter_rows(lambda: container.open(members[0]), paths[0], dialect)
            ),
            None,
        )
        if first is None:
            raise ValueError(f"{paths[0]} is empty")
        columns = tuple(resolver.resolve(n) for n in first)
    if len(set(columns)) != len(columns):
        duplicated = sorted({c for c in columns if columns.count(c) > 1})
        raise ValueError(f"resource {name} has more than one column for {', '.join(duplicated)}")

    primary = _as_list(schema.get("primaryKey"))
    id_column = resolver.resolve(primary[0]) if len(primary) == 1 else ""
    row_type, evidence = RowType.OTHER, "unidentified"
    for text, how in ((name, "resource name"), (paths[0], "file name")):
        found = row_type_from_name(text)
        if found is not RowType.OTHER:
            row_type, evidence = found, how
            break
    else:
        found = row_type_from_columns(list(columns))
        if found is not RowType.OTHER:
            row_type, evidence = found, "declared terms"
    table = Table(
        name=name,
        row_type=row_type,
        evidence=evidence,
        declared_core=index == 0,
        files=tuple(paths),
        columns=columns,
        id_column=id_column,
        link_column="",
        rows=file_rows(container.open, members, paths, dialect, header_lines),
        null=null,
    )
    return table, schema


def _foreign_keys(
    tables: dict[str, Table],
    schemas: dict[str, dict[str, Any]],
    resolver: TermResolver,
    notes: list[str],
) -> list[Relationship]:
    found: list[Relationship] = []
    for name, schema in schemas.items():
        for key in (
            schema.get("foreignKeys", []) if isinstance(schema.get("foreignKeys"), list) else []
        ):
            reference = key.get("reference") if isinstance(key, dict) else None
            if not isinstance(reference, dict):
                continue
            fields = tuple(resolver.resolve(f) for f in _as_list(key.get("fields")))
            target = str(reference.get("resource") or "")
            parent_fields = tuple(resolver.resolve(f) for f in _as_list(reference.get("fields")))
            if not target or target == name:
                notes.append(f"{name}: a foreign key to the same table is not used as a join")
            elif target not in tables:
                notes.append(f"{name}: foreign key to {target}, which is not a readable resource")
            elif (
                not fields
                or len(fields) != len(parent_fields)
                or not all(tables[name].has_column(f) for f in fields)
                or not all(tables[target].has_column(f) for f in parent_fields)
            ):
                notes.append(f"{name}: foreign key to {target} names columns that are not there")
            else:
                found.append(Relationship(name, fields, target, parent_fields))
    return found


def read_datapackage(path: Path, resolver: TermResolver | None = None) -> Schema:
    """The tables and links of a Data Package: its directory, ``datapackage.json`` or a zip file."""
    resolver = resolver or TermResolver()
    if path.is_file() and path.suffix.lower() != ".zip":
        container, manifest = Container(path.parent), path.name
    else:
        container = Container(path)
        found = container.find(MANIFEST)
        if found is None:
            raise ValueError(f"{path} contains no {MANIFEST}")
        manifest = found
    base = str(PurePosixPath(manifest).parent)
    base = "" if base == "." else base
    descriptor = _json(container, manifest)
    resources = descriptor.get("resources") if isinstance(descriptor, dict) else None
    if not isinstance(resources, list) or not resources:
        raise ValueError(f"{manifest} lists no resources")
    notes: list[str] = []
    tables: dict[str, Table] = {}
    schemas: dict[str, dict[str, Any]] = {}
    for index, resource in enumerate(resources):
        if not isinstance(resource, dict):
            continue
        made = _table(resource, index, container, base, resolver, notes)
        if made is None:
            continue
        table, schema = made
        if table.name in tables:
            raise ValueError(f"two resources are called {table.name}")
        tables[table.name] = table
        schemas[table.name] = schema
    if not tables:
        raise ValueError(f"{manifest} has no resource with a readable data file")
    declared = _foreign_keys(tables, schemas, resolver, notes)
    ordered = tuple(tables.values())
    inferred = infer_relationships(ordered, declared)
    return Schema(path.name, "datapackage", ordered, tuple(declared + inferred), tuple(notes))
