"""The application facade: everything the command line and a GUI do, as library calls.

``Workbench.prepare`` opens the data, applies filters, selects and binds Tests and plans
Measures (the preflight); ``run`` carries out a whole run and writes its outputs;
``run_isolated`` runs one Test on the data and keeps its Responses in memory. Each takes an
optional :class:`ProgressListener` and :class:`CancellationToken`. Nothing here prints or
imports a GUI toolkit.
"""

import json
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import IO, Any, TypeVar, cast

from bdq_qc.ffdq import (
    ConfigurationError,
    Context,
    Registry,
    discover,
    multirecord_measures,
    standard_tests,
)

from ..ingest import JoinPolicy, OpenedInput, open_input, save_view
from ..model import Dataset, FilterSummary, SyntheticMarkers, scan_markers
from ..policy import PlannedTest, TestPlan, TestStatus, build_plan, load_definitions
from ..report import ReportInfo, render_markdown, render_text
from ..reporting import (
    XlsxUnavailable,
    build_provenance,
    render_html,
    render_jsonld,
    render_turtle,
    write_xlsx,
    xlsx_available,
)
from ..run import (
    AmendedCsv,
    Binding,
    Change,
    MeasureAccumulator,
    MeasureSpec,
    PipelineOptions,
    RecordResponse,
    RecordResult,
    RegistryFactory,
    RetryPolicy,
    RunStats,
    RunSummary,
    Scheduling,
    Unable,
    bind_test,
    build_context,
    execute,
    observe_context,
    parse_parameters,
    plan_measures,
    split_items,
    stream,
    write_changes,
    write_jsonl,
)
from ..run.binding import is_counting_measure
from ..terms import TermResolver
from .builders import parse_filters
from .events import CancellationToken, ProgressListener, RunCancelled, WorkbenchError
from .parameters import load_parameters, merge_parameters

LANE_NAMES = ("cpu", "network")
T = TypeVar("T")


def _closing(items: Iterator[T]) -> "closing[Generator[T, None, None]]":
    """Close a generator on leaving the block, so its workers shut down when a run stops early."""
    return closing(cast("Generator[T, None, None]", items))


def parse_join_policies(items: Sequence[str]) -> tuple[JoinPolicy | None, dict[str, JoinPolicy]]:
    """``--join-policy`` values: ``POLICY`` for every table, ``TABLE=POLICY`` for one."""
    default: JoinPolicy | None = None
    per_table: dict[str, JoinPolicy] = {}
    for item in items:
        table, equals, name = item.rpartition("=")
        try:
            policy = JoinPolicy(name.strip().lower())
        except ValueError:
            known = ", ".join(p.value for p in JoinPolicy)
            raise WorkbenchError(
                f"--join-policy expects [TABLE=]POLICY, POLICY one of {known}"
            ) from None
        if equals:
            per_table[table.strip()] = policy
        else:
            default = policy
    return default, per_table


def select_tests(
    registry: Registry, requested: Sequence[str]
) -> tuple[list[str], list[PlannedTest]]:
    """Test labels or GUIDs, comma-separated or repeated; ``all`` is every implemented Test.

    Returns the SingleRecord Test labels and the MultiRecord Measures.
    """
    names = [n.strip() for item in requested for n in item.split(",") if n.strip()]
    known = {key: t for t in standard_tests() for key in (t.label, t.guid)}
    chosen: list[str] = []
    measures: dict[str, PlannedTest] = {}

    def add_measure(label: str, guid: str, kind: str) -> None:
        measures.setdefault(
            guid, PlannedTest(label, guid, kind, "MeasurementPolicy", TestStatus.MULTIRECORD)
        )

    for name in names:
        if name == "all":
            infos = [registry.info(label) for label in registry.labels()]
            single = {i.guid for i in infos if i.resource_type == "SingleRecord"}
            aggregated = {m.guid: m.aggregated_guid for m in multirecord_measures()}
            for info in infos:
                if info.resource_type == "SingleRecord":
                    chosen.append(info.label)
                elif aggregated.get(info.guid) in single:  # not a Measure of an absent Test
                    add_measure(info.label, info.guid, info.kind)
            continue
        standard = known.get(name)
        if standard is not None and standard.resource_type != "SingleRecord":
            add_measure(standard.label, standard.guid, standard.kind)
            continue
        chosen.append(registry.info(name).label)  # unknown names raise
    return list(dict.fromkeys(chosen)), list(measures.values())


def plan_items(
    registry: Registry,
    plan: TestPlan | None,
    labels: Sequence[str],
    dataset_terms: Sequence[str],
    parameters: Mapping[str, str],
    measures: Sequence[PlannedTest] = (),
) -> tuple[list[Binding | Unable], list[PlannedTest]]:
    """Items to run in order (plan first, then explicit Tests), and the Measures selected."""
    by_guid = {t.guid: t for t in standard_tests()}
    items: list[Binding | Unable] = []
    selected: dict[str, PlannedTest] = {}
    seen: set[str] = set()
    for test in plan.tests if plan else ():
        seen.add(test.guid)
        if test.status is TestStatus.RUNNABLE:
            items.append(bind_test(registry.info(test.guid), dataset_terms, parameters))
        elif test.status is TestStatus.MULTIRECORD:
            selected[test.guid] = test
        else:
            standard = by_guid.get(test.guid)
            reason = (
                "no implementation of this Test is installed"
                if test.status is TestStatus.UNIMPLEMENTED
                else "the Policy names a Test the standard baseline does not list"
            )
            items.append(
                Unable(
                    test.label, test.guid, standard.version if standard else "", test.kind, reason
                )
            )
    for label in labels:
        info = registry.info(label)
        if info.guid not in seen:
            items.append(bind_test(info, dataset_terms, parameters))
    for measure in measures:
        selected.setdefault(measure.guid, measure)
    return items, sorted(selected.values(), key=lambda m: m.label)


@dataclass
class RunRequest:
    """Everything a run needs to know; the fields mirror the command line's options.

    ``param`` are ``term=value`` texts and ``parameters_file`` a parameter file; the
    texts override the file. ``filters`` are ``term=value|value`` texts.
    """

    input: Path
    tests: Sequence[str] = ()
    use_case: str | None = None
    definitions: Sequence[Path] = ()
    param: Sequence[str] = ()
    parameters_file: Path | None = None
    filters: Sequence[str] = ()
    exclude: Sequence[str] = ()
    skip_unbound: bool = False
    table: str | None = None
    view: Path | None = None
    auto_view: bool = False
    join_policy: Sequence[str] = ()
    save_view: Path | None = None
    output: Path = Path("bdq-responses.jsonl")
    changes: Path | None = None
    amended_csv: Path | None = None
    measures: Path | None = None
    measure_phase: str | None = None
    report: Path | None = None
    rdf: Path | None = None
    xlsx: Path | None = None
    summary: Path | None = None
    report_date: str | None = None
    workers: int = 1
    processes: int = 1
    start_method: str | None = None
    network_limit: int | None = None
    retries: int = 2
    retry_delay: float = 0.5
    lane: Sequence[str] = ()
    dedup: bool = True
    replay: Sequence[str] = ()
    live: Sequence[str] = ()


@dataclass(frozen=True)
class PreflightRow:
    """One line of the preflight grid."""

    label: str
    guid: str
    kind: str
    status: str  # BOUND, PARTIAL, UNBOUND, UNABLE_TO_RUN or MULTIRECORD
    runnable: bool
    notes: tuple[str, ...] = ()
    parameters: Mapping[str, str] = field(default_factory=dict)


@dataclass
class Prepared:
    """The data and Tests of a run, ready to run."""

    request: RunRequest
    registry: Registry
    context: Context
    resolver: TermResolver
    parameters: dict[str, str]
    plan: TestPlan | None
    opened: OpenedInput
    dataset: Dataset
    filter_summary: FilterSummary | None
    markers: SyntheticMarkers
    items: list[Binding | Unable]
    chosen: list[PlannedTest]
    specs: list[MeasureSpec]
    warnings: list[str]
    skipped: list[str] = field(default_factory=list)

    def rows(self) -> list[PreflightRow]:
        out: list[PreflightRow] = []
        for item in self.items:
            if isinstance(item, Unable):
                out.append(
                    PreflightRow(
                        item.label, item.guid, item.kind, "UNABLE_TO_RUN", False, (item.reason,)
                    )
                )
            else:
                info = item.info
                out.append(
                    PreflightRow(
                        item.label,
                        info.guid,
                        info.kind,
                        item.status.value,
                        True,
                        tuple(item.diagnostics()),
                        item.parameters,
                    )
                )
        out += [PreflightRow(s.label, s.guid, "Measure", "MULTIRECORD", True) for s in self.specs]
        return out

    def text(self) -> str:
        """The preflight as the command line prints it."""
        lines = ["Preflight: Tests and their binding to the data", ""]
        for item in self.items:
            if isinstance(item, Unable):
                lines.append(f"{item.label}: UNABLE_TO_RUN ({item.reason})")
                continue
            lines.append(f"{item.label}: {item.status.value}")
            lines.extend(f"    {note}" for note in item.diagnostics())
        if self.specs:
            lines += ["", "Measures:"]
            lines += [f"{s.label}: {s.state.value}" for s in self.specs]
        if self.warnings:
            lines += ["", *[f"warning: {w}" for w in self.warnings]]
        return "\n".join(lines) + "\n"


@dataclass
class RunResult:
    """What a run produced. After cancellation the outputs are partial and no report is written."""

    summary: RunSummary
    stats: RunStats
    cancelled: bool = False
    prepared: Prepared | None = None
    info: ReportInfo | None = None
    outputs: dict[str, Path] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.summary.text()


@dataclass
class IsolatedResult:
    """One Test run alone on (some of) the data, its Responses kept in memory."""

    binding: Binding
    responses: list[RecordResponse]
    changes: list[Change]
    records: int
    status_counts: dict[str, int]
    cancelled: bool = False


class Workbench:
    """The registry and provider configuration the calls below work with."""

    def __init__(
        self,
        registry: Registry | None = None,
        provider_options: Mapping[str, Any] | None = None,
    ) -> None:
        self.registry = registry or discover()
        self.provider_options = provider_options

    def _bound(self, request: RunRequest) -> tuple[Registry, Context]:
        try:
            context = observe_context(
                build_context(request.replay, request.live, self.provider_options)
            )
        except (ConfigurationError, ValueError) as error:
            raise WorkbenchError(str(error)) from None
        return self.registry.bind(context), context

    def scheduling(self, request: RunRequest) -> Scheduling:
        if request.processes < 1:
            raise WorkbenchError("--processes must be at least 1")
        if request.processes > 1 and request.workers > 1:
            raise WorkbenchError("use --processes or --workers (threads), not both")
        if request.retries < 0 or request.retry_delay < 0:
            raise WorkbenchError("--retries and --retry-delay must not be negative")
        if request.network_limit is not None and request.network_limit < 1:
            raise WorkbenchError("--network-limit must be at least 1")
        overrides: dict[str, str] = {}
        for item in request.lane:
            test, equals, lane = item.rpartition("=")
            if not equals or not test or lane not in LANE_NAMES:
                raise WorkbenchError(f"--lane expects TEST=cpu or TEST=network, not {item!r}")
            overrides[test] = lane
        factory = None
        if request.processes > 1:
            factory = RegistryFactory(
                tuple(request.replay),
                tuple(request.live),
                tuple(sorted((self.provider_options or {}).items())),
            )
        return Scheduling(
            request.processes,
            factory,
            request.start_method,
            request.network_limit,
            RetryPolicy(
                request.retries + 1, request.retry_delay, max(10.0, request.retry_delay * 20)
            ),
            overrides,
            local=bool(request.replay) and not request.live,
        )

    def open(self, request: RunRequest, resolver: TermResolver | None = None) -> OpenedInput:
        """Open the request's input (CSV/TSV, archive or package, with its view)."""
        default, per_table = parse_join_policies(request.join_policy)
        if request.view is not None and (request.auto_view or request.join_policy):
            raise WorkbenchError("--view cannot be combined with --auto-view or --join-policy")
        try:
            return open_input(
                Path(request.input),
                resolver or TermResolver(),
                table=request.table,
                view=request.view,
                auto_view=request.auto_view,
                multi_policy=default or JoinPolicy.FIRST,
                policies=per_table,
            )
        except (ValueError, OSError) as error:
            raise WorkbenchError(str(error)) from None

    def prepare(
        self,
        request: RunRequest,
        listener: ProgressListener | None = None,
        cancel: CancellationToken | None = None,
        *,
        require_tests: bool = True,
    ) -> Prepared:
        """Open the data, filter it, select and bind the Tests, plan the Measures.

        Raises ``WorkbenchError`` for anything wrong with the request. With
        ``require_tests`` off a request naming no Tests is accepted (a GUI opening data
        before the user chooses).
        """
        listener = listener or ProgressListener()
        registry, context = self._bound(request)
        if request.xlsx and not xlsx_available():
            raise WorkbenchError("--xlsx needs openpyxl: pip install 'py-bdq-workbench[xlsx]'")
        self.scheduling(request)
        if request.workers < 1:
            raise WorkbenchError("--workers must be at least 1")
        resolver = TermResolver()
        try:
            labels, measures = select_tests(registry, request.tests)
            from_file = (
                load_parameters(request.parameters_file, resolver)
                if request.parameters_file
                else {}
            )
            parameters = merge_parameters(from_file, parse_parameters(request.param, resolver))
            filters = parse_filters(request.filters, resolver)
            plan = None
            if request.use_case:
                definitions = load_definitions([Path(f) for f in request.definitions])
                plan = build_plan(
                    definitions, definitions.find_use_case(request.use_case), registry
                )
        except (KeyError, ValueError, LookupError) as error:
            raise WorkbenchError(str(error)) from None
        if require_tests and not labels and not measures and plan is None:
            raise WorkbenchError("no Tests selected; use --tests or --use-case")
        listener.phase_started("open")
        try:
            opened = self.open(request, resolver)
        finally:
            listener.phase_finished("open")
        dataset = opened.dataset
        for note in opened.notes:
            listener.note(note)
        if request.save_view and opened.view is not None:
            save_view(opened.view, Path(request.save_view))
        summary: FilterSummary | None = None
        if filters:
            listener.phase_started("filter")
            try:
                dataset, summary = dataset.filtered(filters)
            finally:
                listener.phase_finished("filter")
            listener.filtered(summary)
            for term in summary.unknown_terms:
                listener.warning(f"filter term {term} is not in the data")
        if cancel:
            cancel.check()
        markers = scan_markers(dataset)
        listener.phase_started("preflight")
        try:
            items, chosen = plan_items(registry, plan, labels, dataset.terms, parameters, measures)
            skipped = self._skip(items, request)
            try:
                registry.check_providers(
                    context, [i.info.guid for i in items if isinstance(i, Binding)]
                )
            except ConfigurationError as error:
                why = (
                    "the --replay/--live context lacks it"
                    if context.bound
                    else "py_bdq_qc has no client for it"
                )
                raise WorkbenchError(f"{error} ({why})") from None
            try:
                registry.check_datasets([i.info.guid for i in items if isinstance(i, Binding)])
            except ConfigurationError as error:
                raise WorkbenchError(str(error)) from None
            specs, warnings = plan_measures(chosen, registry, items)
        finally:
            listener.phase_finished("preflight")
        return Prepared(
            request,
            registry,
            context,
            resolver,
            parameters,
            plan,
            opened,
            dataset,
            summary,
            markers,
            items,
            chosen,
            specs,
            warnings,
            skipped,
        )

    @staticmethod
    def _skip(items: list[Binding | Unable], request: RunRequest) -> list[str]:
        """Drop the Tests the request excludes (and, on request, those with no input term)."""
        excluded = {e.strip() for item in request.exclude for e in item.split(",") if e.strip()}
        skipped: list[str] = []
        kept: list[Binding | Unable] = []
        for item in items:
            guid = item.info.guid if isinstance(item, Binding) else item.guid
            unbound = (
                request.skip_unbound
                and isinstance(item, Binding)
                and item.status.value == "UNBOUND"
            )
            if item.label in excluded or guid in excluded or unbound:
                skipped.append(item.label)
            else:
                kept.append(item)
        items[:] = kept
        return skipped

    def preflight(
        self,
        request: RunRequest,
        listener: ProgressListener | None = None,
        cancel: CancellationToken | None = None,
    ) -> Prepared:
        """``prepare``; its ``rows()`` and ``text()`` are the preflight grid."""
        return self.prepare(request, listener, cancel)

    def run(
        self,
        request: RunRequest,
        listener: ProgressListener | None = None,
        cancel: CancellationToken | None = None,
        stats: RunStats | None = None,
        prepared: Prepared | None = None,
    ) -> RunResult:
        """Carry out the run and write the outputs the request names.

        Pass ``prepared`` (from ``prepare`` with the same request) to run what the user
        reviewed. Raises ``WorkbenchError`` for a bad request; returns a result with
        ``cancelled`` set when the token was cancelled (outputs are then partial).
        """
        listener = listener or ProgressListener()
        stats = stats if stats is not None else RunStats()
        try:
            ready = prepared or self.prepare(request, listener, cancel)
        except RunCancelled:
            listener.finished(True, stats)
            return RunResult(RunSummary(request.input.name), stats, True)
        if ready.skipped:
            listener.note(f"left out {len(ready.skipped)} Test(s): {', '.join(ready.skipped)}")
        for warning in ready.warnings:
            listener.warning(warning)
        scheduling = self.scheduling(request)
        items = ready.items
        dataset = ready.dataset
        registry = ready.registry
        has_amendments = any(
            (i.info.kind if isinstance(i, Binding) else i.kind) == "Amendment" for i in items
        )
        phase = request.measure_phase or ("POST_AMENDMENT" if has_amendments else "PRE_AMENDMENT")
        accumulator = MeasureAccumulator(ready.specs, registry, phase)
        bindings = tuple(i for i in items if isinstance(i, Binding))
        unable = tuple(i for i in items if isinstance(i, Unable))
        summary = RunSummary(dataset.name, bindings=bindings, unable=unable, markers=ready.markers)
        _, amendments, cycle = split_items(items)
        if cycle:
            listener.warning(f"Amendments with a dependency cycle keep their order: {cycle}")
        extra = [
            argument.term
            for item in amendments
            if isinstance(item, Binding)
            for argument in item.info.arguments
            if argument.role == "ActedUpon" and argument.term not in dataset.terms
        ]
        total = ready.filter_summary.kept if ready.filter_summary else None
        cancelled = False
        listener.phase_started("run", total)
        try:
            with ExitStack() as stack:
                handle = stack.enter_context(
                    open(request.output, "w", encoding="utf-8", newline="\n")  # noqa: SIM115
                )
                changes_out = (
                    stack.enter_context(
                        open(request.changes, "w", encoding="utf-8", newline="\n")  # noqa: SIM115
                    )
                    if request.changes
                    else None
                )
                amended = (
                    AmendedCsv(
                        stack.enter_context(
                            open(request.amended_csv, "w", encoding="utf-8", newline="")  # noqa: SIM115
                        ),
                        [*dataset.terms, *dict.fromkeys(extra)],
                    )
                    if request.amended_csv
                    else None
                )
                if not request.dedup and request.workers == 1 and request.processes == 1:
                    self._per_record(
                        dataset, items, registry, handle, summary, accumulator, phase,
                        scheduling, stats, listener, cancel, amended, changes_out,
                    )  # fmt: skip
                else:
                    options = PipelineOptions(
                        measure_phase=phase,
                        streamed=accumulator.wanted - accumulator.whole,
                        whole=accumulator.whole,
                        dedup=request.dedup,
                        amended_terms=amended.terms if amended else None,
                        changes=changes_out is not None,
                    )
                    with _closing(
                        stream(
                            dataset,
                            items,
                            registry,
                            options,
                            workers=request.workers,
                            scheduling=scheduling,
                            stats=stats,
                        )
                    ) as chunks:
                        for chunk in chunks:
                            handle.write(chunk.text)
                            if changes_out:
                                changes_out.write(chunk.changes)
                            if amended:
                                amended.write_text(chunk.amended)
                            summary.merge(chunk.summary)
                            for guid, response, n in chunk.measures:
                                accumulator.add(guid, response, n)
                            for guid, record, response in chunk.whole:
                                accumulator.add(guid, response, 1, record)
                            listener.records_done(stats.records, stats)
                            if cancel:
                                cancel.check()
        except RunCancelled:
            cancelled = True
        finally:
            listener.phase_finished("run")
            listener.finished(cancelled, stats)
        summary.measures = accumulator.results()
        if cancelled:
            return RunResult(summary, stats, True, ready)
        return self._reports(request, ready, summary, stats, phase, listener)

    def _per_record(
        self,
        dataset: Dataset,
        items: Sequence[Binding | Unable],
        registry: Registry,
        handle: IO[str],
        summary: RunSummary,
        accumulator: MeasureAccumulator,
        phase: str,
        scheduling: Scheduling,
        stats: RunStats,
        listener: ProgressListener,
        cancel: CancellationToken | None,
        amended: AmendedCsv | None,
        changes_out: IO[str] | None,
    ) -> None:
        """The debugging run: each Test called directly on every record, one Response object each.

        It shares no code with the chunked pipeline (``run/pipeline.py``), which makes it the
        reference the pipeline is compared with.
        """

        def on_result(result: RecordResult) -> None:
            listener.records_done(stats.records, stats)
            if cancel:
                cancel.check()
            summary.add_result(result)
            if amended:
                amended.write(result)
            if changes_out:
                write_changes(result.changes, changes_out)

        wanted = accumulator.wanted

        def tee() -> Iterator[RecordResponse]:
            for response in execute(
                dataset,
                items,
                registry,
                on_result,
                workers=1,
                dedup=False,
                scheduling=scheduling,
                stats=stats,
            ):
                summary.add(response)
                if (
                    response.typed is not None
                    and response.guid in wanted
                    and response.phase == phase
                ):
                    accumulator.add(response.guid, response.typed, 1, response.record)
                yield response

        write_jsonl(tee(), handle)

    def _reports(
        self,
        request: RunRequest,
        ready: Prepared,
        summary: RunSummary,
        stats: RunStats,
        phase: str,
        listener: ProgressListener,
    ) -> RunResult:
        result = RunResult(summary, stats, False, ready)
        result.outputs["responses"] = Path(request.output)
        for name in ("changes", "amended_csv", "measures"):
            if getattr(request, name):
                result.outputs[name] = Path(getattr(request, name))
        if request.measures:
            with open(request.measures, "w", encoding="utf-8", newline="\n") as out:
                for measure in summary.measures:
                    out.write(json.dumps(asdict(measure), ensure_ascii=False) + "\n")
        plan = ready.plan
        opened = ready.opened
        if request.report or request.rdf or request.xlsx:
            listener.phase_started("report")
            started = request.report_date or datetime.now(timezone.utc).strftime(
                "%Y-%m-%d %H:%M:%SZ"
            )
            info = ReportInfo(
                use_case=plan.use_case.name if plan else None,
                use_case_iri=plan.use_case.iri if plan else None,
                use_case_label=plan.use_case.label if plan else None,
                policies=[(p.kind, len(p.test_guids)) for p in plan.policies] if plan else (),
                filters=request.filters,
                parameters=ready.parameters,
                warnings=[*opened.notes, *ready.warnings],
                dataset_view=opened.view.describe() if opened.view is not None else None,
                measure_phase=phase.lower().replace("_", "-") if ready.specs else None,
                provenance=build_provenance(
                    started,
                    Path(request.input),
                    replay=request.replay,
                    live=request.live,
                    measure_phase=phase if ready.specs else None,
                    settings={"Input format": opened.format},
                ),
            )
            result.info = info
            try:
                if request.report:
                    suffix = Path(request.report).suffix.lower()
                    render = (
                        render_text
                        if suffix == ".txt"
                        else render_html
                        if suffix in (".html", ".htm")
                        else render_markdown
                    )
                    Path(request.report).write_text(
                        render(summary, info), encoding="utf-8", newline="\n"
                    )
                    result.outputs["report"] = Path(request.report)
                if request.rdf:
                    jsonld = Path(request.rdf).suffix.lower() in (".jsonld", ".json")
                    rdf = render_jsonld(summary, info) if jsonld else render_turtle(summary, info)
                    Path(request.rdf).write_text(rdf, encoding="utf-8", newline="\n")
                    result.outputs["rdf"] = Path(request.rdf)
                if request.xlsx:
                    try:
                        write_xlsx(
                            Path(request.xlsx),
                            summary,
                            info,
                            responses=Path(request.output),
                            dataset=ready.dataset,
                            amended_csv=Path(request.amended_csv) if request.amended_csv else None,
                        )
                    except XlsxUnavailable as error:
                        raise WorkbenchError(str(error)) from None
                    result.outputs["xlsx"] = Path(request.xlsx)
            finally:
                listener.phase_finished("report")
        if request.summary:
            Path(request.summary).write_text(summary.text(), encoding="utf-8")
            result.outputs["summary"] = Path(request.summary)
        return result

    def run_isolated(
        self,
        request: RunRequest,
        label: str,
        *,
        limit: int | None = None,
        listener: ProgressListener | None = None,
        cancel: CancellationToken | None = None,
    ) -> IsolatedResult:
        """Run one Test, by itself, on the request's data (the first ``limit`` records).

        The request's Tests, Use Case and output files are ignored; its input, view,
        filters, parameters and providers apply. Responses stay in memory, with the
        Amendment's changes for an Amendment.
        """
        listener = listener or ProgressListener()
        single = replace(request, tests=[label], use_case=None, exclude=(), skip_unbound=False)
        ready = self.prepare(single, listener, cancel)
        bound = [i for i in ready.items if isinstance(i, Binding)]
        if not bound:
            raise WorkbenchError(
                f"{label} is a MultiRecord Measure and runs only with the other Tests"
                if ready.chosen
                else f"cannot run {label}"
            )
        binding = bound[0]
        if is_counting_measure(binding.info):
            raise WorkbenchError(
                f"{label} counts the Responses of other Tests and cannot run alone"
            )
        dataset = ready.dataset
        if limit is not None:
            whole = dataset
            dataset = Dataset(
                whole.name,
                whole.terms,
                lambda: islice(whole.records(), limit),
                whole.relational,
                whole.notes,
            )
        responses: list[RecordResponse] = []
        changes: list[Change] = []
        counts: dict[str, int] = {}
        records = 0
        stats = RunStats()
        scheduling = self.scheduling(single)
        cancelled = False

        def on_result(result: RecordResult) -> None:
            nonlocal records
            records += 1
            changes.extend(result.changes)
            listener.records_done(records, stats)
            if cancel:
                cancel.check()

        listener.phase_started("run", limit)
        try:
            with _closing(
                execute(
                    dataset,
                    [binding],
                    ready.registry,
                    on_result,
                    workers=single.workers,
                    scheduling=scheduling,
                    stats=stats,
                )
            ) as results:
                for response in results:
                    responses.append(response)
                    counts[response.status] = counts.get(response.status, 0) + 1
        except RunCancelled:
            cancelled = True
        finally:
            listener.phase_finished("run")
            listener.finished(cancelled, stats)
        return IsolatedResult(binding, responses, changes, records, counts, cancelled)
