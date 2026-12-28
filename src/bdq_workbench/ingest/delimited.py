"""Delimited text (CSV/TSV) input, streamed and safe for NUL characters.

Python 3.10's ``csv`` module rejects raw U+0000, which the BDQ conformance data
contains deliberately; NULs are swapped for a private-use placeholder while
parsing and restored in every value, giving the same records on every version.
"""

import csv
from collections.abc import Iterator
from pathlib import Path

from ..model import Dataset, Record, SourceRef
from ..terms import TermResolver

PLACEHOLDER = "\ue000"


def _delimiter(path: Path, delimiter: str | None) -> str:
    if delimiter:
        return delimiter
    return "\t" if path.suffix.lower() in {".tsv", ".tab", ".txt"} else ","


def _lines(handle: Iterator[str], name: str) -> Iterator[str]:
    for line in handle:
        if PLACEHOLDER in line:
            raise ValueError(f"{name} contains U+E000, which is reserved for NUL handling")
        yield line.replace("\x00", PLACEHOLDER)


def _restore(text: str) -> str:
    return text.replace(PLACEHOLDER, "\x00")


def read_header(path: str | Path, delimiter: str | None = None) -> list[str]:
    """The column names of a delimited file."""
    path = Path(path)
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = csv.reader(_lines(handle, str(path)), delimiter=_delimiter(path, delimiter))
        try:
            return [_restore(name) for name in next(rows)]
        except StopIteration:
            raise ValueError(f"{path} is empty") from None


def read_delimited(
    path: str | Path,
    resolver: TermResolver | None = None,
    *,
    delimiter: str | None = None,
) -> Dataset:
    """A dataset over a delimited file; each iteration reads the file again.

    With a ``resolver`` the header names become canonical terms; without one
    they are kept as written. A short row leaves its missing cells absent
    (``None``). Raises ``ValueError`` for duplicate columns or malformed CSV.
    """
    path = Path(path)
    sep = _delimiter(path, delimiter)
    header = read_header(path, sep)
    terms = [resolver.resolve(name) if resolver else name for name in header]
    if len(set(terms)) != len(terms):
        duplicates = sorted({t for t in terms if terms.count(t) > 1})
        raise ValueError(f"{path} has more than one column for {', '.join(duplicates)}")

    def open_records() -> Iterator[Record]:
        with open(path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(_lines(handle, str(path)), delimiter=sep)
            try:
                next(reader)
                previous = reader.line_num
                for number, row in enumerate(reader, start=1):
                    first = previous + 1
                    previous = reader.line_num
                    values = {term: _restore(cell) for term, cell in zip(terms, row, strict=False)}
                    yield Record(number, values, SourceRef(path.name, first))
            except csv.Error as error:
                raise ValueError(f"{path}: malformed CSV: {error}") from error

    return Dataset(path.name, tuple(terms), open_records)
