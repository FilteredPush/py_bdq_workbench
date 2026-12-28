"""The data after Amendments, as CSV: the initial terms, then terms Amendments may add."""

import csv
from collections.abc import Sequence
from typing import IO

from .execute import RecordResult


class AmendedCsv:
    """Writes each record's final values; column names are the canonical ``prefix:term``.

    An absent term is written as an empty cell.
    """

    def __init__(self, handle: IO[str], terms: Sequence[str]) -> None:
        self.terms = tuple(terms)
        self._handle = handle
        self._writer = csv.writer(handle, lineterminator="\n")
        self._writer.writerow(self.terms)

    def write(self, result: RecordResult) -> None:
        self._writer.writerow([result.final.get(t) or "" for t in self.terms])

    def write_text(self, rows: str) -> None:
        """Rows already formatted by a pipeline (``ChunkOutput.amended``)."""
        self._handle.write(rows)
