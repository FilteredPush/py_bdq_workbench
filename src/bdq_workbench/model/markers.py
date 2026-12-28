"""Markers of synthetic and modified example data.

The BDQ "Guide to Marking and Identifying Synthetic and Modified Data"
(https://rs.tdwg.org/bdq/doc/synthetic/) asks producers to mark such records, and says
consumers must not treat them as actual biodiversity data. Each record is counted once,
under its strongest marker: wholly synthetic, then modified from real data, then carrying
only the example institution (``example.org``). Terms match by local name and values
ignoring case and surrounding whitespace.
"""

from dataclasses import dataclass

from .identify import describe_record
from .record import Dataset, Record

SYNTHETIC_COLLECTION_ID = "urn:uuid:0b1b9546-64aa-446b-bd9c-cbb0eacf4332"
MODIFIED_COLLECTION_ID = "urn:uuid:1887c794-7291-4005-8eee-1afbe9d7814e"
_EXAMPLE_IDS = (
    "http://example.org/",
    "http://example.org",
    "https://example.org/",
    "https://example.org",
)
SAMPLE_SIZE = 5


@dataclass(frozen=True)
class SyntheticMarkers:
    scanned: int = 0
    synthetic: int = 0
    modified: int = 0
    example_institution: int = 0
    samples: tuple[str, ...] = ()

    @property
    def marked(self) -> int:
        return self.synthetic + self.modified + self.example_institution

    def summary_line(self) -> str:
        if not self.scanned:
            return "not checked"
        if not self.marked:
            return f"none detected in {self.scanned} input records"
        parts = [
            f"{n} {text}"
            for n, text in (
                (self.synthetic, "wholly synthetic"),
                (self.modified, "modified from real data"),
                (self.example_institution, "with the example.org institution only"),
            )
            if n
        ]
        return (
            f"{self.marked} of {self.scanned} input records are marked as synthetic or "
            f"modified example data ({', '.join(parts)})"
        )

    def warning(self) -> str:
        """The text shown at the head of every report when any marker is present."""
        examples = f" Examples: {', '.join(self.samples)}." if self.samples else ""
        return (
            "This input contains records marked as synthetic or modified example data under "
            "the BDQ Guide to Marking and Identifying Synthetic and Modified Data. Such "
            "records do not represent actual biodiversity data: do not use these results, or "
            "the data, in biodiversity analyses." + examples
        )


def _value(record: Record, local_name: str) -> str:
    for term, value in record.values.items():
        if term.rpartition(":")[2].lower() == local_name.lower() and value is not None:
            return value.strip().lower()
    return ""


def _rank(record: Record) -> int:
    """0 synthetic, 1 modified, 2 example institution only, 3 unmarked."""
    code, collection_id = _value(record, "collectionCode"), _value(record, "collectionID")
    if code == "synthetic example" or collection_id == SYNTHETIC_COLLECTION_ID:
        return 0
    if (
        code == "modified example"
        or collection_id == MODIFIED_COLLECTION_ID
        or _value(record, "relationshipOfResource") == "source for modified example record"
    ):
        return 1
    if _value(record, "institutionCode") == "example.org" or (
        _value(record, "institutionID") in _EXAMPLE_IDS
    ):
        return 2
    return 3


def scan_markers(dataset: Dataset) -> SyntheticMarkers:
    counts = [0, 0, 0, 0]
    samples: list[str] = []
    for record in dataset.records():
        rank = _rank(record)
        counts[rank] += 1
        if rank < 3 and len(samples) < SAMPLE_SIZE:
            samples.append(describe_record(record))
    return SyntheticMarkers(sum(counts), counts[0], counts[1], counts[2], tuple(samples))
