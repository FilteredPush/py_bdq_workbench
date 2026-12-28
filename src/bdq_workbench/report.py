"""The human-readable report, as Markdown or plain text, from one run summary.

Both formats render the same document model, so they cannot disagree.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .run.binding import is_counting_measure
from .run.summary import RunSummary


@dataclass
class ReportInfo:
    """What the report says about the run beyond the counts."""

    use_case: str | None = None
    use_case_iri: str | None = None
    use_case_label: str | None = None
    policies: Sequence[tuple[str, int]] = ()
    filters: Sequence[str] = ()
    parameters: Mapping[str, str] = field(default_factory=dict)
    warnings: Sequence[str] = ()
    dataset_view: str | None = None
    measure_phase: str | None = None
    deferred_measures: int = 0
    provenance: Mapping[str, str] = field(default_factory=dict)


Block = tuple[Any, ...]


def _counts(counter: Mapping[str, int]) -> str:
    return ", ".join(f"{k}: {v}" for k, v in sorted(counter.items())) or "no responses"


def _counts_by_value(counter: Mapping[str, int]) -> str:
    def order(key: str) -> tuple[int, int, str]:
        return (0, int(key), key) if key.isdigit() else (1, 0, key)

    return ", ".join(f"{k}: {counter[k]}" for k in sorted(counter, key=order))


def build_document(summary: RunSummary, info: ReportInfo) -> list[Block]:
    doc: list[Block] = [("title", f"BDQ data quality report: {summary.dataset}")]
    if summary.markers is not None and summary.markers.marked:
        doc.append(("warning", summary.markers.warning()))
    overview = [
        ["Records", str(summary.records)],
        ["Tests run or attempted", str(len(summary.bindings) + len(summary.unable))],
        ["Responses", str(summary.responses)],
    ]
    if info.use_case:
        overview.insert(0, ["Use Case", info.use_case])
        overview.append(["Policies", ", ".join(f"{k} ({n} Tests)" for k, n in info.policies)])
    if summary.markers is not None:
        overview.append(["Synthetic or modified example data", summary.markers.summary_line()])
    if info.dataset_view:
        overview.append(["Dataset view", info.dataset_view])
    overview.extend(["Record filter", f] for f in info.filters)
    overview.extend(["Parameter", f"{k} = {v}"] for k, v in sorted(info.parameters.items()))
    doc += [("h", "Overview"), ("table", ["Item", "Value"], overview)]
    if info.warnings:
        doc += [("h", "Warnings"), ("list", list(info.warnings))]

    rows = []
    for binding in summary.bindings:
        if is_counting_measure(binding.info):
            continue
        counts: Mapping[str, int] = summary.by_test.get(binding.label, {})
        after = summary.post.get(binding.label)
        shown = _counts(counts)
        if after is not None and after != counts:
            shown += f"; after amendment: {_counts(after)}"
        rows.append([binding.label, binding.status.value, shown])
    if rows:
        doc += [
            ("h", "Results by Test"),
            (
                "p",
                "Results are COMPLIANT / NOT_COMPLIANT, POTENTIAL_ISSUE / NOT_ISSUE, AMENDED "
                "and so on as the Test defines them; a Response without a result is shown by its "
                "status, such as INTERNAL_PREREQUISITES_NOT_MET.",
            ),
            ("table", ["Test", "Binding", "Responses"], rows),
        ]
        notes = [f"{b.label}: {note}" for b in summary.bindings for note in b.diagnostics()]
        if notes:
            doc += [("h", "Binding notes"), ("list", notes)]
    if summary.post or summary.changes_applied or summary.conflicts:
        doc += [
            ("h", "Amendments"),
            (
                "table",
                ["Item", "Count"],
                [
                    ["Changes applied", str(summary.changes_applied)],
                    ["Records changed", str(summary.amended_records)],
                    ["Conflicting proposals not applied", str(summary.conflicts)],
                ],
            ),
        ]
    if summary.amended_by:
        doc += [
            ("h", "Amendments by Test"),
            (
                "table",
                ["Test", "Term", "Changes applied"],
                [
                    [label, term, str(n)]
                    for label, terms in sorted(summary.amended_by.items())
                    for term, n in sorted(terms.items())
                ],
            ),
        ]
    if summary.attention_total:
        listed = len(summary.attention)
        note = (
            f"{summary.attention_total} records have a NOT_COMPLIANT or POTENTIAL_ISSUE result "
            "before amendment"
            + (f"; the first {listed} are listed." if listed < summary.attention_total else ":")
        )
        doc += [
            ("h", "Records needing attention"),
            ("p", note),
            (
                "table",
                ["Record", "Tests"],
                [[a.name, ", ".join(a.labels)] for a in summary.attention],
            ),
        ]
    if summary.counting:
        doc += [
            ("h", "Per-record counting Measures"),
            (
                "p",
                "Each record gets one result per Measure and phase: the number of its own "
                "Responses that match. Only Tests that were run on the record are counted. "
                "The cells show the count and the number of records with that count.",
            ),
            (
                "table",
                ["Measure", "Phase", "Records by count"],
                [
                    [label, phase, _counts_by_value(counts)]
                    for label, phases in sorted(summary.counting.items())
                    for phase, counts in sorted(phases.items())
                ],
            ),
        ]
    if summary.measures:
        phase = f" (Responses taken {info.measure_phase})" if info.measure_phase else ""
        doc += [
            ("h", "Measures" + phase),
            (
                "table",
                ["Measure", "Status", "Result", "Responses aggregated"],
                [
                    [m.label, m.status, "" if m.result is None else str(m.result), str(m.inputs)]
                    for m in summary.measures
                ],
            ),
        ]
    if info.deferred_measures:
        doc.append(("p", f"{info.deferred_measures} MultiRecord Measures were not evaluated."))
    if summary.unable:
        doc += [
            ("h", "Tests that could not run"),
            ("p", "Every record has an UNABLE_TO_RUN Response for each of these Tests."),
            ("table", ["Test", "Reason"], [[u.label, u.reason] for u in summary.unable]),
        ]
    if summary.external:
        doc += [
            ("h", "External prerequisites not met"),
            (
                "p",
                "These Tests could not reach a service or vocabulary they need; "
                "check providers and network access.",
            ),
            (
                "table",
                ["Test", "Records"],
                [[k, str(v)] for k, v in sorted(summary.external.items())],
            ),
        ]
    if summary.errors:
        doc += [
            ("h", "Tests that raised an error"),
            (
                "p",
                "A Test raised an exception on these records; each has an ERROR Response "
                "whose comment names it, and the run continued.",
            ),
            (
                "table",
                ["Test", "Records"],
                [[k, str(v)] for k, v in sorted(summary.errors.items())],
            ),
        ]
    if info.provenance:
        doc += [
            ("h", "Provenance"),
            ("table", ["Item", "Value"], [[k, v] for k, v in info.provenance.items()]),
        ]
    return doc


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(summary: RunSummary, info: ReportInfo) -> str:
    out: list[str] = []
    for block in build_document(summary, info):
        kind = block[0]
        if kind == "title":
            out.append(f"# {block[1]}\n")
        elif kind == "h":
            out.append(f"## {block[1]}\n")
        elif kind == "p":
            out.append(f"{block[1]}\n")
        elif kind == "warning":
            out.append(f"> **Warning:** {block[1]}\n")
        elif kind == "list":
            out.append("\n".join(f"- {_cell(item)}" for item in block[1]) + "\n")
        elif kind == "table":
            header, rows = block[1], block[2]
            lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
            lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
            out.append("\n".join(lines) + "\n")
    return "\n".join(out)


def render_text(summary: RunSummary, info: ReportInfo) -> str:
    out: list[str] = []
    for block in build_document(summary, info):
        kind = block[0]
        if kind == "title":
            out.append(f"{block[1]}\n{'=' * len(block[1])}\n")
        elif kind == "h":
            out.append(f"{block[1]}\n{'-' * len(block[1])}")
        elif kind == "p":
            out.append(f"{block[1]}\n")
        elif kind == "warning":
            out.append(f"WARNING: {block[1]}\n")
        elif kind == "list":
            out.append("\n".join(f"  * {item}" for item in block[1]) + "\n")
        elif kind == "table":
            header, rows = block[1], block[2]
            widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
            for row in [header, *rows]:
                cells = [str(c).ljust(w) for c, w in zip(row, widths, strict=True)]
                out.append("  " + "  ".join(cells).rstrip())
            out.append("")
    return "\n".join(out)
