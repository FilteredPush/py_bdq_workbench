"""A plain-text summary of a run, built from the Responses."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..model import Record, SyntheticMarkers, describe_record
from .binding import Binding, Unable, is_counting_measure
from .execute import RecordResponse, RecordResult
from .measures import MeasureResult

ATTENTION_CAP = 100
ATTENTION_RESULTS = ("NOT_COMPLIANT", "POTENTIAL_ISSUE")


def _order(item: tuple[str, int]) -> tuple[int, int, str]:
    key = item[0]
    return (0, int(key), key) if key.isdigit() else (1, 0, key)


def summary_key(counting: bool, status: str, result: Any) -> str:
    """The value a Response is tabulated under: its result where that is text, else its status."""
    if counting:
        return str(result) if result is not None else status
    return result if isinstance(result, str) else status


@dataclass(frozen=True)
class Attention:
    """A record with a NOT_COMPLIANT or POTENTIAL_ISSUE result before amendment."""

    record: int
    name: str
    labels: tuple[str, ...]


@dataclass
class SummaryPart:
    """What a run of some records adds to a ``RunSummary``, to be merged in input order.

    Built by a pipeline worker for its chunk. ``tally`` counts Responses by (Test label,
    phase, status, tabulation key) in the order they first occurred, so merging parts in
    record order leaves every counter in the order a record-by-record run would.
    """

    records: int = 0
    responses: int = 0
    tally: dict[tuple[str, str, str, str], int] = field(default_factory=dict)
    amended_records: int = 0
    changes_applied: int = 0
    conflicts: int = 0
    amended_by: dict[str, Counter[str]] = field(default_factory=dict)
    attention: list[Attention] = field(default_factory=list)
    attention_total: int = 0


@dataclass
class RunSummary:
    dataset: str
    records: int = 0
    responses: int = 0
    bindings: tuple[Binding, ...] = ()
    unable: tuple[Unable, ...] = ()
    by_test: dict[str, Counter[str]] = field(default_factory=dict)
    external: Counter[str] = field(default_factory=Counter)
    errors: Counter[str] = field(default_factory=Counter)
    post: dict[str, Counter[str]] = field(default_factory=dict)
    amended_records: int = 0
    changes_applied: int = 0
    conflicts: int = 0
    counting: dict[str, dict[str, Counter[str]]] = field(default_factory=dict)  # label, phase
    measures: list[MeasureResult] = field(default_factory=list)
    attention: list[Attention] = field(default_factory=list)  # the first ATTENTION_CAP records
    attention_total: int = 0
    markers: SyntheticMarkers | None = None
    amended_by: dict[str, Counter[str]] = field(default_factory=dict)  # Test -> term -> changes

    def __post_init__(self) -> None:
        self._counting_labels = {b.label for b in self.bindings if is_counting_measure(b.info)}

    def text(self) -> str:
        lines = [
            f"BDQ run summary for {self.dataset}",
            f"Records: {self.records}",
            f"Tests: {len(self.bindings) + len(self.unable)}",
            f"Responses: {self.responses}",
        ]
        if self.markers is not None:
            lines.append(f"Synthetic or modified example data: {self.markers.summary_line()}")
            if self.markers.marked:
                lines.append(f"WARNING: {self.markers.warning()}")
        lines.append("")
        for binding in self.bindings:
            if is_counting_measure(binding.info):
                continue
            counts = self.by_test.get(binding.label, Counter())
            shown = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "no responses"
            lines.append(f"{binding.label} [{binding.status.value}]: {shown}")
            after = self.post.get(binding.label)
            if after is not None and after != counts:
                shown_after = ", ".join(f"{k}={v}" for k, v in sorted(after.items()))
                lines.append(f"    after amendment: {shown_after}")
            lines.extend(f"    note: {note}" for note in binding.diagnostics())
        if self.post or self.changes_applied or self.conflicts:
            lines += [
                "",
                f"Amendments: {self.changes_applied} changes applied in {self.amended_records} "
                f"records; {self.conflicts} conflicting proposals not applied",
            ]
        if self.counting:
            lines += ["", "Per-record counting Measures (count: records):"]
            for label, phases in sorted(self.counting.items()):
                for phase, counts in sorted(phases.items()):
                    shown = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=_order))
                    lines.append(f"  {label} [{phase}]: {shown}")
        if self.measures:
            lines += ["", "MultiRecord Measures:"]
            lines += [
                f"  {m.label}: {m.result if m.result is not None else m.status}"
                f" ({m.inputs} Responses)"
                for m in self.measures
            ]
        if self.unable:
            lines += ["", f"Tests that could not run ({len(self.unable)}), UNABLE_TO_RUN:"]
            lines += [f"  {u.label}: {u.reason}" for u in self.unable]
        if self.external:
            lines += ["", "Tests with external prerequisites not met (check providers/network):"]
            lines += [f"  {label}: {n} records" for label, n in sorted(self.external.items())]
        if self.errors:
            lines += ["", "Tests that raised an error (ERROR Responses; see the comment):"]
            lines += [f"  {label}: {n} records" for label, n in sorted(self.errors.items())]
        return "\n".join(lines) + "\n"

    def add_result(self, result: "RecordResult") -> None:
        applied = [c for c in result.changes if c.applied]
        self.amended_records += 1 if applied else 0
        self.changes_applied += len(applied)
        self.conflicts += len(result.changes) - len(applied)
        for change in applied:
            self.amended_by.setdefault(change.label, Counter())[change.term] += 1
        labels = tuple(
            dict.fromkeys(
                r.label
                for r in result.responses
                if r.phase == "PRE_AMENDMENT" and r.result in ATTENTION_RESULTS
            )
        )
        if labels:
            self.attention_total += 1
            if len(self.attention) < ATTENTION_CAP:
                source = result.responses[0].source
                name = describe_record(Record(result.record, result.initial, source))
                self.attention.append(Attention(result.record, name, labels))

    def is_counting(self, label: str) -> bool:
        return label in self._counting_labels

    def add(self, response: RecordResponse) -> None:
        self.records = max(self.records, response.record)
        self.responses += 1
        key = summary_key(response.label in self._counting_labels, response.status, response.result)
        self.tabulate(response.label, response.phase, response.status, key, 1)

    def tabulate(self, label: str, phase: str, status: str, key: str, n: int) -> None:
        """Count ``n`` Responses of one Test, phase, status and tabulation key."""
        if label in self._counting_labels:  # other Measures read data like a Test
            self.counting.setdefault(label, {}).setdefault(phase, Counter())[key] += n
            return
        if phase == "POST_AMENDMENT":
            self.post.setdefault(label, Counter())[key] += n
            return
        self.by_test.setdefault(label, Counter())[key] += n
        if status == "EXTERNAL_PREREQUISITES_NOT_MET":
            self.external[label] += n
        elif status == "ERROR":
            self.errors[label] += n

    def merge(self, part: SummaryPart) -> None:
        """Add what a chunk of records contributed; parts must come in record order."""
        self.records = max(self.records, part.records)
        self.responses += part.responses
        for (label, phase, status, key), n in part.tally.items():
            self.tabulate(label, phase, status, key, n)
        self.amended_records += part.amended_records
        self.changes_applied += part.changes_applied
        self.conflicts += part.conflicts
        for label, terms in part.amended_by.items():
            self.amended_by.setdefault(label, Counter()).update(terms)
        self.attention_total += part.attention_total
        room = ATTENTION_CAP - len(self.attention)
        if room > 0:
            self.attention.extend(part.attention[:room])


def summarize(
    dataset: str,
    bindings: tuple[Binding, ...],
    responses: Iterable[RecordResponse],
    unable: tuple[Unable, ...] = (),
) -> RunSummary:
    summary = RunSummary(dataset, bindings=bindings, unable=unable)
    for response in responses:
        summary.add(response)
    return summary
