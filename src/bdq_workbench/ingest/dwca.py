"""Darwin Core Archives: ``meta.xml``, a core table and extension tables.

A table's columns are the terms ``meta.xml`` names by column index; ``id`` and
``coreid`` columns are kept only to join extension rows to their core row. An
archive without ``meta.xml`` is one delimited file with a header row.
"""

import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from ..terms import TermResolver
from .container import Container
from .delimited import Dialect, iter_rows
from .schema import (
    COREID_COLUMN,
    ID_COLUMN,
    Relationship,
    RowType,
    Schema,
    Table,
    file_rows,
    row_type_from_columns,
    row_type_from_name,
)

_ESCAPES = {"\\t": "\t", "\\n": "\n", "\\r": "\r", "\\\\": "\\"}
_DATA_SUFFIXES = (".txt", ".csv", ".tsv", ".tab")


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _local(child.tag) == name]


def _unescape(text: str) -> str:
    return _ESCAPES.get(text, text)


def parse_meta(data: bytes) -> ET.Element:
    """The root of a ``meta.xml``; documents with a DOCTYPE or entities are refused."""
    head = data.lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise ValueError("meta.xml declares a DOCTYPE or entities, which are not read")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"meta.xml is not well-formed XML: {error}") from error
    if _local(root.tag) != "archive":
        raise ValueError("meta.xml does not describe an archive")
    return root


def _index(element: ET.Element | None, what: str) -> int | None:
    if element is None:
        return None
    try:
        value = int(element.get("index", ""))
    except ValueError:
        raise ValueError(f"meta.xml {what} has no integer index") from None
    if value < 0:
        raise ValueError(f"meta.xml {what} has a negative index")
    return value


def _table(
    element: ET.Element,
    container: Container,
    base: str,
    resolver: TermResolver,
    declared_core: bool,
) -> Table:
    kind = _local(element.tag)
    locations = [
        (loc.text or "").strip()
        for files in _children(element, "files")
        for loc in _children(files, "location")
    ]
    if not [loc for loc in locations if loc]:
        raise ValueError(f"meta.xml <{kind}> names no <location>")
    members = [container.resolve(base, loc) for loc in locations if loc]
    names = [loc for loc in locations if loc]

    names_by_index: dict[int, str] = {}
    constants: dict[str, str] = {}
    for field_element in _children(element, "field"):
        iri = field_element.get("term", "").strip()
        if not iri:
            continue
        term = resolver.resolve(iri)
        index = _index(field_element, f"field {iri}") if field_element.get("index") else None
        if index is None:
            default = field_element.get("default")
            if default is not None:
                constants[term] = default
            continue
        if index in names_by_index:
            raise ValueError(f"meta.xml {names[0]}: columns {index} named twice")
        names_by_index[index] = term
    id_index = _index(next(iter(_children(element, "id")), None), "id")
    core_id_index = _index(next(iter(_children(element, "coreid")), None), "coreid")
    if id_index is not None:
        names_by_index.setdefault(id_index, ID_COLUMN)
    if core_id_index is not None:
        names_by_index.setdefault(core_id_index, COREID_COLUMN)
    width = max(names_by_index, default=-1) + 1
    columns = tuple(names_by_index.get(i, "") for i in range(width))
    named = [c for c in columns if c]
    if len(set(named)) != len(named):
        duplicated = sorted({c for c in named if named.count(c) > 1})
        raise ValueError(f"{names[0]} has more than one column for {', '.join(duplicated)}")

    delimiter = _unescape(element.get("fieldsTerminatedBy", ","))
    enclosed = _unescape(element.get("fieldsEnclosedBy", '"'))
    if len(delimiter) != 1 or len(enclosed) > 1:
        raise ValueError(
            f"{names[0]}: fieldsTerminatedBy {delimiter!r} and fieldsEnclosedBy {enclosed!r} "
            "must each be one character"
        )
    dialect = Dialect(delimiter, enclosed or None, encoding=element.get("encoding", "UTF-8"))
    try:
        header_lines = int(element.get("ignoreHeaderLines", "0") or "0")
    except ValueError:
        raise ValueError(f"{names[0]}: ignoreHeaderLines is not a number") from None

    row_type, evidence = _row_type(element.get("rowType", ""), names[0], columns)
    id_column = columns[id_index] if id_index is not None else ""
    link_column = columns[core_id_index] if core_id_index is not None else ""
    return Table(
        name=names[0],
        row_type=row_type,
        evidence=evidence,
        declared_core=declared_core,
        files=tuple(names),
        columns=columns,
        id_column=id_column,
        link_column=link_column,
        rows=file_rows(container.open, members, names, dialect, max(0, header_lines)),
        constants=constants,
    )


def _row_type(declared: str, name: str, columns: tuple[str, ...]) -> tuple[RowType, str]:
    for text, evidence in ((declared, f"declared rowType {declared}"), (name, "file name")):
        found = row_type_from_name(text) if text else RowType.OTHER
        if found is not RowType.OTHER:
            return found, evidence
    found = row_type_from_columns([c for c in columns if c])
    return found, "declared terms" if found is not RowType.OTHER else "unidentified"


def _conventional(container: Container, resolver: TermResolver) -> Schema:
    names = container.names()
    pick = container.find("occurrence.txt") or next(
        (n for n in names if n.lower().endswith(_DATA_SUFFIXES)), None
    )
    if pick is None:
        raise ValueError(f"{container.path.name} has no meta.xml and no .txt or .csv data file")
    suffix = PurePosixPath(pick).suffix.lower()
    dialect = Dialect("," if suffix == ".csv" else "\t", None if suffix != ".csv" else '"')
    header = next(
        (cells for _, cells in iter_rows(lambda: container.open(pick), pick, dialect)), None
    )
    if not header:
        raise ValueError(f"{pick} is empty")
    columns = tuple(resolver.resolve(name) for name in header)
    if len(set(columns)) != len(columns):
        raise ValueError(f"{pick} has more than one column for the same term")
    row_type, evidence = _row_type("", pick, columns)
    table = Table(
        name=PurePosixPath(pick).name,
        row_type=row_type,
        evidence=evidence,
        declared_core=True,
        files=(pick,),
        columns=columns,
        id_column="",
        link_column="",
        rows=file_rows(container.open, [pick], [PurePosixPath(pick).name], dialect, 1),
    )
    return Schema(
        container.path.name,
        "dwca",
        (table,),
        (),
        ("no meta.xml: read the one data file as delimited text with a header row",),
    )


def read_dwca(path: Path, resolver: TermResolver | None = None) -> Schema:
    """The tables and links of a Darwin Core Archive, as a zip file or a directory."""
    resolver = resolver or TermResolver()
    container = Container(path)
    meta = container.find("meta.xml")
    if meta is None:
        return _conventional(container, resolver)
    base = str(PurePosixPath(meta).parent)
    base = "" if base == "." else base
    root = parse_meta(container.read(meta))
    cores = _children(root, "core")
    if len(cores) != 1:
        raise ValueError("meta.xml must declare exactly one <core>")
    core = _table(cores[0], container, base, resolver, True)
    extensions = [
        _table(element, container, base, resolver, False)
        for element in _children(root, "extension")
    ]
    names = [t.name for t in (core, *extensions)]
    if len(set(names)) != len(names):
        raise ValueError("meta.xml names the same data file for more than one table")
    relationships: list[Relationship] = []
    notes: list[str] = []
    for extension in extensions:
        link = extension.link_column
        if not link:
            notes.append(f"{extension.name} declares no coreid and cannot be joined")
        elif not core.id_column:
            notes.append(f"{core.name} declares no id, so {extension.name} cannot be joined to it")
        else:
            relationships.append(
                Relationship(extension.name, (link,), core.name, (core.id_column,))
            )
    return Schema(path.name, "dwca", (core, *extensions), tuple(relationships), tuple(notes))
