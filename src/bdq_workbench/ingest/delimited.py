"""Delimited text (CSV/TSV) input, streamed and safe for NUL characters.

Python 3.10's ``csv`` module rejects raw U+0000, which the BDQ conformance data
contains deliberately; NULs are swapped for a private-use placeholder while
parsing and restored in every value, giving the same records on every version.

:func:`iter_rows` is the one row reader: plain files, Darwin Core Archive tables
and Data Package resources all go through it.
"""

import csv
import io
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Literal

from ..model import Dataset, Record, SourceRef
from ..terms import TermResolver

PLACEHOLDER = "\ue000"


@dataclass(frozen=True)
class Dialect:
    """How a delimited file is written (the CSV dialect and its text encoding)."""

    delimiter: str = ","
    quotechar: str | None = '"'
    escapechar: str | None = None
    doublequote: bool = True
    skipinitialspace: bool = False
    commentchar: str | None = None
    encoding: str = "utf-8"


def _delimiter(path: Path, delimiter: str | None) -> str:
    if delimiter:
        return delimiter
    return "\t" if path.suffix.lower() in {".tsv", ".tab", ".txt"} else ","


class _Lines:
    """Lines for the csv reader: NUL-safe, counted, with comment lines dropped."""

    def __init__(self, handle: Iterator[str], name: str, comment: str | None) -> None:
        self._handle = handle
        self._name = name
        self._comment = comment
        self.physical = 0
        self.first: int | None = None

    def __iter__(self) -> Iterator[str]:
        for line in self._handle:
            self.physical += 1
            if self._comment and line.startswith(self._comment):
                continue
            if PLACEHOLDER in line:
                raise ValueError(
                    f"{self._name} contains U+E000, which is reserved for NUL handling"
                )
            if self.first is None:
                self.first = self.physical
            yield line.replace("\x00", PLACEHOLDER)


def _restore(text: str) -> str:
    return text.replace(PLACEHOLDER, "\x00")


def _codec(encoding: str) -> str:
    return "utf-8-sig" if encoding.lower().replace("_", "-") in {"utf-8", "utf8"} else encoding


def iter_rows(
    opener: Callable[[], IO[bytes]],
    name: str,
    dialect: Dialect = Dialect(),  # noqa: B008
    *,
    skip_blank: bool = False,
) -> Iterator[tuple[int, list[str]]]:
    """Every row of a delimited file as ``(first line number, cells)``.

    The line number is the physical line the row starts on, counting from 1; rows
    with quoted line breaks span several. Header rows are rows like the others.
    Raises ``ValueError`` for a malformed file or text that does not decode.
    """
    try:
        codec = _codec(dialect.encoding)
        "".encode(codec)
    except LookupError:
        raise ValueError(f"{name}: unknown text encoding {dialect.encoding!r}") from None
    quoting: Literal[0, 3] = csv.QUOTE_MINIMAL if dialect.quotechar else csv.QUOTE_NONE
    with io.TextIOWrapper(opener(), encoding=codec, newline="") as handle:
        lines = _Lines(handle, name, dialect.commentchar)
        reader = csv.reader(
            iter(lines),
            delimiter=dialect.delimiter,
            quotechar=dialect.quotechar or '"',
            quoting=quoting,
            escapechar=dialect.escapechar,
            doublequote=dialect.doublequote,
            skipinitialspace=dialect.skipinitialspace,
        )
        try:
            while True:
                lines.first = None
                try:
                    cells = next(reader)
                except StopIteration:
                    return
                if skip_blank and not cells:
                    continue
                yield lines.first or lines.physical, [_restore(cell) for cell in cells]
        except csv.Error as error:
            raise ValueError(f"{name}: malformed CSV: {error}") from error
        except UnicodeDecodeError as error:
            raise ValueError(f"{name}: not valid {dialect.encoding} text: {error}") from error


def _file_rows(path: Path, delimiter: str) -> Iterator[tuple[int, list[str]]]:
    return iter_rows(lambda: open(path, "rb"), str(path), Dialect(delimiter))  # noqa: SIM115


def read_header(path: str | Path, delimiter: str | None = None) -> list[str]:
    """The column names of a delimited file."""
    path = Path(path)
    for _, cells in _file_rows(path, _delimiter(path, delimiter)):
        return cells
    raise ValueError(f"{path} is empty")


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
        rows = _file_rows(path, sep)
        next(rows)
        for number, (line, row) in enumerate(rows, start=1):
            values = dict(zip(terms, row, strict=False))
            yield Record(number, values, SourceRef(path.name, line))

    return Dataset(path.name, tuple(terms), open_records)
