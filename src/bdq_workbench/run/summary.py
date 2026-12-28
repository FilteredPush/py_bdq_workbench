"""A plain-text summary of a run, built from the Responses."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from .binding import Binding, Unable
from .execute import RecordResponse


@dataclass
class RunSummary:
    dataset: str
    records: int = 0
    responses: int = 0
    bindings: tuple[Binding, ...] = ()
    unable: tuple[Unable, ...] = ()
    by_test: dict[str, Counter[str]] = field(default_factory=dict)
    external: Counter[str] = field(default_factory=Counter)

    def text(self) -> str:
        lines = [
            f"BDQ run summary for {self.dataset}",
            f"Records: {self.records}",
            f"Tests: {len(self.bindings) + len(self.unable)}",
            f"Responses: {self.responses}",
            "",
        ]
        for binding in self.bindings:
            counts = self.by_test.get(binding.label, Counter())
            shown = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "no responses"
            lines.append(f"{binding.label} [{binding.status.value}]: {shown}")
            lines.extend(f"    note: {note}" for note in binding.diagnostics())
        if self.unable:
            lines += ["", f"Tests that could not run ({len(self.unable)}), UNABLE_TO_RUN:"]
            lines += [f"  {u.label}: {u.reason}" for u in self.unable]
        if self.external:
            lines += ["", "Tests with external prerequisites not met (check providers/network):"]
            lines += [f"  {label}: {n} records" for label, n in sorted(self.external.items())]
        return "\n".join(lines) + "\n"

    def add(self, response: RecordResponse) -> None:
        self.records = max(self.records, response.record)
        self.responses += 1
        key = response.result if isinstance(response.result, str) else response.status
        self.by_test.setdefault(response.label, Counter())[key] += 1
        if response.status == "EXTERNAL_PREREQUISITES_NOT_MET":
            self.external[response.label] += 1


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
