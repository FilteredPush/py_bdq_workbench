"""The XLSX report (optional extra ``xlsx``, needs ``openpyxl``).

Sheets: Summary, Tests, Measures, Amendments, Attention, Validations, Issues, Amendment
Responses, Unresolved, Initial Values and Final Values. The data sheets stream from the
Responses file and the data files in openpyxl's write-only mode, and stop at a row cap with a
closing note, so memory and size stay bounded. The file is made reproducible: fixed document
properties and fixed archive timestamps, so equal inputs give equal bytes.
"""

import csv
import io
import json
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from ..model import Dataset, Record
from ..report import ReportInfo, build_document
from ..run.binding import is_counting_measure
from ..run.output import read_jsonl
from ..run.summary import RunSummary

ROW_CAP = 100_000
_FIXED_TIME = datetime(2000, 1, 1)
_ARCHIVE_TIME = (1980, 1, 1, 0, 0, 0)
_MODIFIED = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")
_UNRESOLVED = {
    "EXTERNAL_PREREQUISITES_NOT_MET",
    "INTERNAL_PREREQUISITES_NOT_MET",
    "UNABLE_TO_RUN",
    "ERROR",
}
_RESPONSE_HEAD = ["Record", "File", "Line", "Test", "Phase", "Status", "Result", "Comment"]


class XlsxUnavailable(RuntimeError):
    """openpyxl is not installed."""


def xlsx_available() -> bool:
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        return False
    return True


def _response_row(row: dict[str, Any]) -> list[Any]:
    result = row["result"]
    if isinstance(result, dict):
        result = json.dumps(result, sort_keys=True, ensure_ascii=False)
    return [
        row["record"],
        row["file"],
        row["line"],
        row["label"],
        row["phase"],
        row["status"],
        result,
        row["comment"],
    ]


def write_xlsx(
    path: Path,
    summary: RunSummary,
    info: ReportInfo,
    *,
    responses: Path | None = None,
    dataset: Dataset | None = None,
    amended_csv: Path | None = None,
    row_cap: int = ROW_CAP,
) -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    except ImportError as error:
        raise XlsxUnavailable(
            "the XLSX report needs openpyxl: pip install 'py-bdq-workbench[xlsx]'"
        ) from error

    workbook = Workbook(write_only=True)
    workbook.properties.creator = "py_bdq_workbench"
    workbook.properties.created = _FIXED_TIME
    workbook.properties.modified = _FIXED_TIME
    workbook.properties.title = f"BDQ data quality report: {summary.dataset}"

    def sheet(name: str, head: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
        ws = workbook.create_sheet(name)

        def cells(values: Sequence[Any]) -> list[Any]:
            out: list[Any] = []
            for value in values:
                if isinstance(value, str):
                    cell = WriteOnlyCell(ws, value=ILLEGAL_CHARACTERS_RE.sub("", value))
                    cell.data_type = "s"  # never a formula, whatever the text starts with
                    out.append(cell)
                else:
                    out.append(value)
            return out

        ws.append(cells(head))
        count = 0
        for count, row in enumerate(rows, 1):  # noqa: B007
            if count > row_cap:
                ws.append(
                    cells([f"Stopped at {row_cap} rows; the full data is in the JSON Lines."])
                )
                return
            ws.append(cells(row))

    summary_rows: list[list[str]] = []
    heading: str | None = None
    for block in build_document(summary, info):
        if block[0] == "h":
            heading = block[1]
        elif block[0] == "warning":
            summary_rows.append(["WARNING", block[1]])
        elif block[0] == "table" and block[1] == ["Item", "Value"]:
            summary_rows += [[], [heading or ""], *block[2]]
    sheet("Summary", ["Item", "Value"], summary_rows)

    tests = []
    for b in summary.bindings:
        if is_counting_measure(b.info):
            continue
        before: Mapping[str, int] = summary.by_test.get(b.label, {})
        after: Mapping[str, int] = summary.post.get(b.label, {})
        tests.append(
            [
                b.label,
                b.info.kind,
                b.status.value,
                _counts(before),
                _counts(after) if after != before else "",
            ]
        )
    tests += [[u.label, u.kind, "UNABLE_TO_RUN", u.reason, ""] for u in summary.unable]
    sheet("Tests", ["Test", "Kind", "Binding", "Before amendment", "After amendment"], tests)
    sheet(
        "Measures",
        ["Measure", "Status", "Result", "Responses aggregated", "Phase", "Comment"],
        [
            [m.label, m.status, _plain(m.result), m.inputs, m.phase, m.comment]
            for m in summary.measures
        ],
    )
    sheet(
        "Amendments",
        ["Test", "Term", "Changes applied"],
        [
            [label, term, n]
            for label, terms in sorted(summary.amended_by.items())
            for term, n in sorted(terms.items())
        ],
    )
    sheet(
        "Attention",
        ["Record", "Number", "Tests"],
        [[a.name, a.record, ", ".join(a.labels)] for a in summary.attention],
    )

    def stream(accept: Callable[[dict[str, Any]], bool]) -> Iterator[list[Any]]:
        if responses is None:
            return
        for row in read_jsonl(responses):
            if accept(dict(row)):
                yield _response_row(dict(row))

    kinds: list[tuple[str, Callable[[dict[str, Any]], bool]]] = [
        ("Validations", lambda r: r["kind"] == "Validation" and r["status"] not in _UNRESOLVED),
        ("Issues", lambda r: r["kind"] == "Issue" and r["status"] not in _UNRESOLVED),
        (
            "Amendment Responses",
            lambda r: r["kind"] == "Amendment" and r["status"] not in _UNRESOLVED,
        ),
    ]
    if any(b.info.kind == "Measure" for b in summary.bindings):  # SingleRecord Measures only
        kinds.append(
            (
                "Record Measures",
                lambda r: r["kind"] == "Measure" and r["status"] not in _UNRESOLVED,
            )
        )
    kinds.append(("Unresolved", lambda r: r["status"] in _UNRESOLVED))
    for name, accept in kinds:
        sheet(name, _RESPONSE_HEAD, stream(accept))
    if dataset is not None:
        extra = ["Source", "Joined rows"] if dataset.relational else []
        sheet(
            "Initial Values",
            ["Record", *dataset.terms, *extra],
            (
                [r.number, *(r.get(t) or "" for t in dataset.terms), *_origin_cells(r, extra)]
                for r in dataset.records()
            ),
        )
    if amended_csv is not None:
        sheet("Final Values", *_final_values(amended_csv))

    buffer = io.BytesIO()
    workbook.save(buffer)
    path.write_bytes(_normalized(buffer.getvalue()))


def _origin_cells(record: Record, extra: list[str]) -> list[str]:
    """Where a record of a relational view came from: its grain row and the rows joined."""
    if not extra:
        return []
    grain = f"{record.source.file}:{record.source.line}" if record.source else ""
    joined = dict.fromkeys(
        f"{cell.source.file}:{cell.source.line}"
        for cells in record.origins.values()
        for cell in cells
    )
    return [grain, "; ".join(joined)]


def _final_values(path: Path) -> tuple[list[str], Iterator[list[str]]]:
    handle = open(path, encoding="utf-8", newline="")  # noqa: SIM115
    reader = csv.reader(handle)
    head = ["Record", *next(reader, [])]

    def rows() -> Iterator[list[str]]:
        with handle:
            for number, row in enumerate(reader, 1):
                yield [str(number), *row]

    return head, rows()


def _counts(counts: Any) -> str:
    return ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, int | float | str):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _normalized(data: bytes) -> bytes:
    """The same archive with fixed timestamps and attributes, entry order kept."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for entry in source.infolist():
            fixed = zipfile.ZipInfo(entry.filename, _ARCHIVE_TIME)
            fixed.compress_type = zipfile.ZIP_DEFLATED
            fixed.create_system = 3
            fixed.external_attr = 0o644 << 16
            content = source.read(entry)
            if entry.filename == "docProps/core.xml":  # openpyxl stamps the save time
                content = _MODIFIED.sub(rb"\g<1>2000-01-01T00:00:00Z\g<2>", content)
            target.writestr(fixed, content)
    return out.getvalue()
