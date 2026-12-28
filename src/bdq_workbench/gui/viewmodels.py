"""The GUI's logic without a toolkit: sessions, preflight, parameters, progress and tasks.

Nothing here imports ``tkinter``, so everything is unit-tested without a display. The
widgets in :mod:`bdq_workbench.gui.window` only show these objects and forward the user's
actions to them. Every function is a call on :mod:`bdq_workbench.app`.
"""

import os
import queue
import subprocess
import sys
import threading
import traceback
import webbrowser
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Generic, TypeVar

from bdq_qc.ffdq import Registry

from ..app import (
    CancellationToken,
    FilterBuilder,
    IsolatedResult,
    ParameterRow,
    PreflightRow,
    Prepared,
    ProgressListener,
    RunCancelled,
    RunRequest,
    RunResult,
    TableOutline,
    ViewBuilder,
    Workbench,
    WorkbenchError,
    distinct_values,
    load_parameters,
    parameter_table,
    save_parameters,
    schema_outline,
    unknown_parameters,
)
from ..ingest import JoinPolicy, Schema, detect_format, load_view, read_header, read_schema
from ..model import Dataset, FilterSummary
from ..policy import load_definitions
from ..reporting import xlsx_available
from ..run import RunStats
from ..terms import TermResolver

T = TypeVar("T")

PHASES = ("open", "filter", "preflight", "run", "report")
PHASE_TITLES = {
    "open": "Open the dataset",
    "filter": "Apply record filters",
    "preflight": "Bind the Tests",
    "run": "Run the Tests",
    "report": "Write reports",
}
REPORT_FORMATS = {"html": ".html", "markdown": ".md", "text": ".txt"}


@dataclass(frozen=True)
class TestChoice:
    """One implemented Test or Measure as the Tests list offers it."""

    __test__ = False  # not a pytest class

    label: str
    kind: str
    resource_type: str


@dataclass(frozen=True)
class UseCaseChoice:
    name: str
    label: str
    policies: str  # e.g. "Validation=30, Amendment=5"

    @property
    def display(self) -> str:
        return f"{self.label} ({self.name})" if self.label != self.name else self.name


class SessionModel:
    """Everything the user chooses before a run, and the request built from it."""

    def __init__(self, workbench: Workbench | None = None) -> None:
        self.workbench = workbench or Workbench()
        self.input: Path | None = None
        self.schema: Schema | None = None
        self.file_terms: tuple[str, ...] = ()  # of a single delimited file, which has no schema
        self.view_builder: ViewBuilder | None = None
        self.filter_builder: FilterBuilder | None = None
        self.use_view = False
        self.use_case: str | None = None
        self.definitions: list[Path] = []
        self.tests: list[str] = []
        self.parameters: dict[str, str] = {}
        self.outdir: Path | None = None
        self.report_format = "html"
        self.write_xlsx = False
        self.write_amended = False
        self.workers = 1
        self.dedup = True
        self.skip_unbound = True
        self.notes: list[str] = []
        self._opened_key: object = None
        self._opened_dataset: Dataset | None = None

    @property
    def registry(self) -> Registry:
        return self.workbench.registry

    def tests_available(self) -> list[TestChoice]:
        found = []
        for label in self.registry.labels():
            info = self.registry.info(label)
            found.append(TestChoice(info.label, info.kind, info.resource_type))
        return found

    def use_cases(self) -> list[UseCaseChoice]:
        try:
            definitions = load_definitions(self.definitions)
        except (OSError, ValueError) as error:
            raise WorkbenchError(f"cannot read the Use Case definitions: {error}") from None
        out = []
        for use_case in definitions.use_cases:
            sizes = ", ".join(
                f"{p.kind.removesuffix('Policy')}={len(p.test_guids)}"
                for p in definitions.policies_for(use_case)
            )
            out.append(UseCaseChoice(use_case.name, use_case.label, sizes))
        return out

    def open_dataset(self, path: Path, grain: str | None = None) -> list[TableOutline]:
        """Read the structure of a CSV/TSV file, Darwin Core Archive or Data Package."""
        path = Path(path)
        resolver = TermResolver()
        try:
            if detect_format(path) == "delimited":
                header = read_header(path)
                self.schema, self.view_builder = None, None
                self.file_terms = tuple(dict.fromkeys(resolver.resolve(c) for c in header if c))
                every_term: dict[str, None] = dict.fromkeys(self.file_terms)
                self.notes = []
            else:
                schema = read_schema(path, resolver)
                builder = ViewBuilder(schema, grain)
                self.schema, self.view_builder = schema, builder
                self.file_terms = ()
                every_term = dict.fromkeys(t for tb in schema.tables for t in tb.term_columns)
                self.notes = list(schema.notes)
        except (ValueError, OSError, KeyError) as error:
            raise WorkbenchError(str(error)) from None
        self.input = path
        self.use_view = False
        self.filter_builder = FilterBuilder(every_term)
        self._opened_key = None
        if self.outdir is None:
            self.outdir = self.input.parent
        return self.outline()

    def outline(self) -> list[TableOutline]:
        if self.input is None:
            return []
        if self.schema is None or self.view_builder is None:
            return [TableOutline(self.input.name, "delimited", True, self.file_terms, False)]
        return schema_outline(self.schema, self.view_builder.grain)

    def tables(self) -> list[str]:
        return [t.name for t in self.schema.tables] if self.schema else []

    @property
    def grain(self) -> str | None:
        return self.view_builder.grain if self.view_builder else None

    def set_grain(self, grain: str) -> None:
        if self.view_builder is None:
            raise WorkbenchError(self.no_tables_message())
        try:
            self.view_builder.set_grain(grain)
        except (KeyError, ValueError) as error:
            raise WorkbenchError(str(error)) from None
        self.use_view = False

    def no_tables_message(self) -> str:
        if self.input is None:
            return "open a dataset first"
        return "a single CSV/TSV file has one table: there is nothing to choose or join"

    def load_view_file(self, path: Path) -> None:
        if self.schema is None:
            raise WorkbenchError(self.no_tables_message())
        try:
            builder = ViewBuilder.from_view(self.schema, load_view(Path(path)))
            builder.view()
        except (ValueError, OSError, KeyError) as error:
            raise WorkbenchError(str(error)) from None
        self.view_builder = builder

    def available_terms(self) -> tuple[str, ...]:
        """The terms the filters and Tests can see: the view's, or the grain table's."""
        if self.schema is None or self.view_builder is None:
            return self.file_terms
        if self.use_view:
            return self.view_builder.mapped_terms()
        return self.schema.table(self.view_builder.grain).term_columns

    # ---- the request -------------------------------------------------------

    def stem(self) -> str:
        return self.input.stem if self.input else "bdq"

    def output_paths(self) -> dict[str, Path]:
        """Where the run writes its files."""
        folder = self.outdir or (self.input.parent if self.input else Path.cwd())
        stem = self.stem()
        found = {
            "output": folder / f"{stem}-bdq-responses.jsonl",
            "measures": folder / f"{stem}-bdq-measures.jsonl",
            "summary": folder / f"{stem}-bdq-summary.txt",
            "report": folder / f"{stem}-bdq-report{REPORT_FORMATS[self.report_format]}",
        }
        if self.write_xlsx:
            found["xlsx"] = folder / f"{stem}-bdq-report.xlsx"
        if self.write_amended:
            found["amended_csv"] = folder / f"{stem}-bdq-amended.csv"
        return found

    def problems(self) -> list[str]:
        found = []
        if self.input is None:
            found.append("choose a dataset")
        if not self.use_case and not self.tests:
            found.append("choose a Use Case or some Tests")
        if self.use_view and self.view_builder is not None:
            found += self.view_builder.problems()
        if self.workers < 1:
            found.append("workers must be at least 1")
        if self.write_xlsx and not xlsx_available():
            found.append("XLSX needs openpyxl: pip install 'py-bdq-workbench[xlsx]'")
        return found

    def request(self, *, for_run: bool = True) -> RunRequest:
        """The facade request for what is chosen. ``for_run`` adds the output files.

        A dataset view in use is saved next to the outputs, because the facade reads it
        from a file (it is also the record of what was run).
        """
        if self.input is None:
            raise WorkbenchError("choose a dataset first")
        paths = self.output_paths() if for_run else {}
        view: Path | None = None
        table: str | None = None
        if self.use_view and self.view_builder is not None:
            view = self.output_paths()["output"].with_name(f"{self.stem()}-bdq-view.yaml")
            view.parent.mkdir(parents=True, exist_ok=True)
            self.view_builder.save(view)
        elif (
            self.view_builder is not None
            and self.schema is not None
            and self.view_builder.grain != self.schema.default_grain().name
        ):
            table = self.view_builder.grain
        filters = self.filter_builder.texts() if self.filter_builder else []
        fields: dict[str, object] = {}
        if for_run:
            fields = {
                "output": paths["output"],
                "measures": paths["measures"],
                "summary": paths["summary"],
                "report": paths["report"],
                "xlsx": paths.get("xlsx"),
                "amended_csv": paths.get("amended_csv"),
            }
        return RunRequest(
            input=self.input,
            tests=list(self.tests),
            use_case=self.use_case,
            definitions=list(self.definitions),
            param=[f"{term}={value}" for term, value in self.parameters.items()],
            filters=filters,
            skip_unbound=self.skip_unbound and for_run,  # the grid shows every Test
            table=table,
            view=view,
            workers=self.workers,
            dedup=self.dedup,
            **fields,  # type: ignore[arg-type]
        )

    def value_choices(self, term: str, limit: int = 50, scan: int = 50000) -> list[tuple[str, int]]:
        """The most frequent values of a term, to offer when building a filter."""
        request = replace(self.request(for_run=False), filters=())
        key = (request.input, request.table, request.view, self.view_builder_state())
        if self._opened_key != key or self._opened_dataset is None:
            self._opened_dataset = self.workbench.open(request).dataset
            self._opened_key = key
        return distinct_values(
            self._opened_dataset, self.filter_builder_resolve(term), limit=limit, scan=scan
        )

    def filter_builder_resolve(self, term: str) -> str:
        assert self.filter_builder is not None
        return self.filter_builder.resolver.resolve(term)

    def view_builder_state(self) -> str:
        if self.use_view and self.view_builder is not None:
            try:
                return self.view_builder.to_yaml()
            except WorkbenchError:
                return "invalid"
        return ""


# ---- preflight ------------------------------------------------------------


class PreflightModel:
    """The preflight grid: each Test, how it binds to the data, and which to leave out."""

    UNRESOLVED = ("UNBOUND", "UNABLE_TO_RUN")

    def __init__(self, prepared: Prepared) -> None:
        self.prepared = prepared
        self.rows: list[PreflightRow] = prepared.rows()
        self.excluded: set[str] = set()

    def labels(self) -> list[str]:
        return [r.label for r in self.rows]

    def toggle(self, label: str) -> bool:
        """Leave a Test out (or back in); returns whether it is now included."""
        if label not in self.labels():
            raise KeyError(label)
        if label in self.excluded:
            self.excluded.discard(label)
        else:
            self.excluded.add(label)
        return label not in self.excluded

    def included(self, row: PreflightRow) -> bool:
        return row.label not in self.excluded

    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for row in self.rows:
            found[row.status] = found.get(row.status, 0) + 1
        return found

    def unresolved(self) -> list[PreflightRow]:
        return [r for r in self.rows if r.status in self.UNRESOLVED]

    def runnable(self) -> list[PreflightRow]:
        return [r for r in self.rows if r.runnable and self.included(r)]

    def can_start(self) -> bool:
        return bool(self.runnable())

    def headline(self) -> str:
        parts = [f"{n} {status}" for status, n in sorted(self.counts().items())]
        text = f"{len(self.rows)} Tests: " + ", ".join(parts) if parts else "no Tests"
        summary = self.prepared.filter_summary
        if summary is not None:
            text += f"; filters keep {summary.kept} of {summary.total} records"
        return text

    def notes(self) -> list[str]:
        return [*self.prepared.opened.notes, *self.prepared.warnings]

    def request(self, base: RunRequest, *, leave_out_unresolved: bool) -> RunRequest:
        """The run request for the choices made in the grid."""
        return replace(
            base,
            exclude=sorted(self.excluded),
            skip_unbound=leave_out_unresolved,
        )

    def reusable(self, request: RunRequest) -> bool:
        """Whether the prepared run is what ``request`` would prepare (nothing left out)."""
        return not request.exclude and not request.skip_unbound


# ---- parameters -----------------------------------------------------------


class ParameterModel:
    """Parameter values by term, with each Test's default beside them."""

    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.values: dict[str, str] = {}

    def rows(self, labels: Iterable[str] | None = None) -> list[ParameterRow]:
        return parameter_table(self.registry, None if labels is None else list(labels), self.values)

    def set_value(self, term: str, value: str | None) -> None:
        """Set a value; ``None`` or empty text goes back to each Test's own default."""
        if value is None or value.strip() == "":
            self.values.pop(term, None)
        else:
            self.values[term] = value.strip()

    def clear(self) -> None:
        self.values.clear()

    def unknown(self, labels: Sequence[str] | None = None) -> list[str]:
        return unknown_parameters(self.values, self.registry, labels)

    def load(self, path: Path) -> list[str]:
        """Read a parameter file into the values; returns the terms no Test declares."""
        try:
            self.values = dict(load_parameters(Path(path), TermResolver()))
        except (ValueError, OSError) as error:
            raise WorkbenchError(str(error)) from None
        return self.unknown()

    def save(self, path: Path) -> None:
        try:
            save_parameters(self.values, Path(path))
        except OSError as error:
            raise WorkbenchError(str(error)) from None


# ---- progress and tasks ---------------------------------------------------


@dataclass(frozen=True)
class TaskEvent:
    name: str
    args: tuple[object, ...] = ()


class QueueListener(ProgressListener):
    """A listener that hands every call to a queue, so the UI thread can read them."""

    def __init__(self, events: "queue.Queue[TaskEvent]") -> None:
        self._events = events

    def phase_started(self, phase: str, total: int | None = None) -> None:
        self._events.put(TaskEvent("phase_started", (phase, total)))

    def phase_finished(self, phase: str) -> None:
        self._events.put(TaskEvent("phase_finished", (phase,)))

    def records_done(self, records: int, stats: RunStats) -> None:
        self._events.put(TaskEvent("records_done", (records, stats.calls, stats.memo_hits)))

    def filtered(self, summary: FilterSummary) -> None:
        self._events.put(TaskEvent("filtered", (summary.kept, summary.total)))

    def note(self, text: str) -> None:
        self._events.put(TaskEvent("note", (text,)))

    def warning(self, text: str) -> None:
        self._events.put(TaskEvent("warning", (text,)))

    def finished(self, cancelled: bool, stats: RunStats) -> None:
        self._events.put(TaskEvent("finished", (cancelled, stats.records)))


class Task(Generic[T]):
    """Work on a worker thread. The UI thread calls ``poll`` and never blocks.

    ``work`` receives a listener (whose calls become events) and a cancellation token.
    Nothing is shared with the UI thread but the queue.
    """

    def __init__(self, work: Callable[[ProgressListener, CancellationToken], T]) -> None:
        self._work = work
        self._events: queue.Queue[TaskEvent] = queue.Queue()
        self.cancel_token = CancellationToken()
        self._thread = threading.Thread(target=self._run, name="bdq-workbench-task", daemon=True)
        self._done = threading.Event()
        self.result: Any = None  # what ``work`` returned; read it after ``done``
        self.error: str | None = None
        self.detail: str = ""
        self.cancelled = False

    def start(self) -> "Task[T]":
        self._thread.start()
        return self

    def cancel(self) -> None:
        self.cancel_token.cancel()

    def _run(self) -> None:
        try:
            self.result = self._work(QueueListener(self._events), self.cancel_token)
        except RunCancelled:
            self.cancelled = True
        except WorkbenchError as error:
            self.error = str(error)
        except Exception as error:  # the GUI shows any failure rather than dying
            self.error = f"{type(error).__name__}: {error}"
            self.detail = traceback.format_exc()
        finally:
            self._done.set()

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    def poll(self) -> list[TaskEvent]:
        """The events since the last call (and a final ``done`` once, after the last)."""
        found: list[TaskEvent] = []
        while True:
            try:
                found.append(self._events.get_nowait())
            except queue.Empty:
                break
        if self.finished and self._events.empty() and not getattr(self, "_reported", False):
            self._reported = True
            found.append(TaskEvent("done"))
        return found

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)


@dataclass
class ProgressState:
    """What the run page shows: stage list, counters and a log, fed by task events."""

    status: dict[str, str] = field(default_factory=lambda: dict.fromkeys(PHASES, "waiting"))
    total: dict[str, int | None] = field(default_factory=dict)
    records: int = 0
    calls: int = 0
    memo_hits: int = 0
    kept: int | None = None
    log: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cancelled: bool = False
    done: bool = False
    error: str | None = None

    def apply(self, event: TaskEvent) -> None:
        match event.name:
            case "phase_started":
                phase, total = event.args
                self.status[str(phase)] = "running"
                self.total[str(phase)] = total if isinstance(total, int) else None
                self.log.append(f"{PHASE_TITLES.get(str(phase), phase)}...")
            case "phase_finished":
                self.status[str(event.args[0])] = "done"
            case "records_done":
                self.records, self.calls, self.memo_hits = (int(a) for a in event.args)  # type: ignore[call-overload]
            case "filtered":
                self.kept = int(event.args[0])  # type: ignore[call-overload]
                self.log.append(f"filters keep {event.args[0]} of {event.args[1]} records")
            case "note":
                self.log.append(f"note: {event.args[0]}")
            case "warning":
                self.warnings.append(str(event.args[0]))
                self.log.append(f"warning: {event.args[0]}")
            case "finished":
                self.cancelled = bool(event.args[0])
            case "done":
                self.done = True

    def fraction(self, phase: str = "run") -> float | None:
        """How far a phase is, when its total is known; ``None`` otherwise."""
        total = self.total.get(phase) or (self.kept if phase == "run" else None)
        if not total:
            return None
        return min(1.0, self.records / total)

    def line(self) -> str:
        found = f"{self.records} records, {self.calls} Test calls"
        if self.memo_hits:
            found += f", {self.memo_hits} answered from the memo"
        return found


# ---- results --------------------------------------------------------------


def open_path(path: Path) -> bool:
    """Open a file with the desktop's default program. Returns whether one was started."""
    try:
        if path.suffix.lower() in (".html", ".htm"):
            return bool(webbrowser.open(path.resolve().as_uri()))
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
            return True
        command = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([command, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


OUTPUT_TITLES = {
    "report": "Human-readable report",
    "summary": "Run summary",
    "responses": "Responses (JSON Lines)",
    "measures": "MultiRecord Measures (JSON Lines)",
    "changes": "Amendment changes",
    "amended_csv": "Amended data (CSV)",
    "rdf": "Report (RDF)",
    "xlsx": "Report (XLSX)",
}


class SummaryModel:
    """What a finished run shows: the summary text and the files it wrote."""

    def __init__(self, result: RunResult, opener: Callable[[Path], bool] = open_path) -> None:
        self.result = result
        self._open = opener

    @property
    def cancelled(self) -> bool:
        return self.result.cancelled

    def text(self) -> str:
        if self.result.cancelled:
            return (
                "The run was cancelled. The responses file is partial and no reports were "
                f"written.\n\n{self.result.text}"
            )
        return self.result.text

    def outputs(self) -> list[tuple[str, Path]]:
        """(title, path) of each written file that exists, the report first."""
        order = {name: i for i, name in enumerate(OUTPUT_TITLES)}
        named = sorted(self.result.outputs.items(), key=lambda kv: order.get(kv[0], 99))
        return [(OUTPUT_TITLES.get(k, k), p) for k, p in named if Path(p).exists()]

    def report_path(self) -> Path | None:
        found = self.result.outputs.get("report")
        return Path(found) if found and Path(found).exists() else None

    def open_report(self) -> bool:
        path = self.report_path()
        return self._open(path) if path else False

    def open(self, path: Path) -> bool:
        return self._open(path)


@dataclass
class IsolatedModel:
    """The Responses of one Test run alone, as a table."""

    result: IsolatedResult

    COLUMNS = ("record", "status", "result", "comment")

    def rows(self, limit: int | None = 1000) -> list[tuple[str, str, str, str]]:
        found = [(str(r.record), r.status, str(r.result), r.comment) for r in self.result.responses]
        return found if limit is None else found[:limit]

    def headline(self) -> str:
        counts = ", ".join(f"{k}={v}" for k, v in sorted(self.result.status_counts.items()))
        state = " (cancelled)" if self.result.cancelled else ""
        return f"{self.result.binding.label}: {self.result.records} records{state}; {counts}"


def join_policy_names() -> list[str]:
    return [policy.value for policy in JoinPolicy]


def describe(values: Mapping[str, str]) -> str:
    return ", ".join(f"{k}={v}" for k, v in values.items())
