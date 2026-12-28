"""Command line entry point."""

import argparse
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from bdq_qc.ffdq import (
    ConfigurationError,
    Registry,
    discover,
    multirecord_measures,
    standard_tests,
)

from . import __version__
from .ingest import (
    JoinPolicy,
    OpenedInput,
    open_input,
    read_schema,
    relation_stats,
    save_view,
    suggest_view,
    view_to_yaml,
)
from .model import Dataset, RecordFilter, scan_markers
from .policy import PlannedTest, TestPlan, TestStatus, build_plan, load_definitions
from .report import ReportInfo, render_markdown, render_text
from .reporting import (
    XlsxUnavailable,
    build_provenance,
    render_html,
    render_jsonld,
    render_turtle,
    write_xlsx,
    xlsx_available,
)
from .run import (
    AmendedCsv,
    Binding,
    MeasureAccumulator,
    MeasureSpec,
    PipelineOptions,
    Progress,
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
from .terms import TermResolver

_context = build_context


def _policies(items: Sequence[str]) -> tuple[JoinPolicy | None, dict[str, JoinPolicy]]:
    """``--join-policy`` values: ``POLICY`` for every table, ``TABLE=POLICY`` for one."""
    default: JoinPolicy | None = None
    per_table: dict[str, JoinPolicy] = {}
    for item in items:
        table, equals, name = item.rpartition("=")
        try:
            policy = JoinPolicy(name.strip().lower())
        except ValueError:
            known = ", ".join(p.value for p in JoinPolicy)
            raise ValueError(
                f"--join-policy expects [TABLE=]POLICY, POLICY one of {known}"
            ) from None
        if equals:
            per_table[table.strip()] = policy
        else:
            default = policy
    return default, per_table


def _open(args: argparse.Namespace, resolver: TermResolver) -> OpenedInput:
    default, per_table = _policies(args.join_policy)
    view = Path(args.view) if args.view else None
    if view is not None and (args.auto_view or args.join_policy):
        raise ValueError("--view cannot be combined with --auto-view or --join-policy")
    return open_input(
        Path(args.input),
        resolver,
        table=args.table,
        view=view,
        auto_view=args.auto_view,
        multi_policy=default or JoinPolicy.FIRST,
        policies=per_table,
    )


def _inspect(args: argparse.Namespace) -> int:
    try:
        schema = read_schema(Path(args.input), TermResolver())
        stats = relation_stats(schema, schema.default_grain().name) if args.counts else {}
    except (ValueError, OSError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    grain = schema.default_grain()
    print(
        f"{schema.source}: {schema.format}, {len(schema.tables)} table(s), "
        f"default grain {grain.name}"
    )
    for table in schema.tables:
        print(f"{table.describe()}: {len(table.term_columns)} columns")
        print(f"    {', '.join(table.term_columns)}")
    for relationship in schema.relationships:
        print(f"relationship: {relationship.describe()}")
    for found in stats.values():
        print(
            f"{grain.name} -> {found.table}: {found.without} of {found.grain_rows} rows without "
            f"a related row, {found.with_many} with several (at most {found.most})"
        )
    for note in schema.notes:
        print(f"note: {note}")
    return 0


def _suggest_view(args: argparse.Namespace) -> int:
    try:
        default, per_table = _policies(args.join_policy)
        schema = read_schema(Path(args.input), TermResolver())
        grain = None
        if args.table:
            found = schema.find(args.table)
            if found is None:
                raise ValueError(f"no table {args.table!r}")
            grain = found.name
        resolver = TermResolver()
        terms = [resolver.resolve(t.strip()) for t in args.terms.split(",")] if args.terms else None
        view = suggest_view(
            schema,
            grain,
            terms=terms,
            multi_policy=default or JoinPolicy.ERROR,
            policies=per_table,
        )
    except (ValueError, OSError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    if args.output:
        save_view(view, Path(args.output))
        print(f"wrote {args.output}: {view.describe()}", file=sys.stderr)
    else:
        print(view_to_yaml(view), end="")
    return 0


def _select(registry: Registry, requested: Sequence[str]) -> tuple[list[str], list[PlannedTest]]:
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


def _plan_items(
    registry: Registry,
    plan: TestPlan | None,
    labels: Sequence[str],
    dataset_terms: Sequence[str],
    parameters: dict[str, str],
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


def _preflight(
    items: Sequence[Binding | Unable], specs: Sequence[MeasureSpec], warnings: Sequence[str]
) -> str:
    lines = ["Preflight: Tests and their binding to the data", ""]
    for item in items:
        if isinstance(item, Unable):
            lines.append(f"{item.label}: UNABLE_TO_RUN ({item.reason})")
            continue
        lines.append(f"{item.label}: {item.status.value}")
        lines.extend(f"    {note}" for note in item.diagnostics())
    if specs:
        lines += ["", "Measures:"]
        lines += [f"{s.label}: {s.state.value}" for s in specs]
    if warnings:
        lines += ["", *[f"warning: {w}" for w in warnings]]
    return "\n".join(lines) + "\n"


def _use_cases(args: argparse.Namespace) -> int:
    definitions = load_definitions([Path(f) for f in args.definitions])
    for use_case in definitions.use_cases:
        policies = definitions.policies_for(use_case)
        sizes = ", ".join(f"{p.kind.removesuffix('Policy')}={len(p.test_guids)}" for p in policies)
        print(f"{use_case.name}\t{use_case.label}\t{sizes}")
    return 0


LANE_NAMES = ("cpu", "network")


def _scheduling(args: argparse.Namespace, options: Mapping[str, Any] | None) -> Scheduling | str:
    """The scheduling the options ask for, or the text of what is wrong with them."""
    if args.processes < 1:
        return "--processes must be at least 1"
    if args.processes > 1 and args.workers > 1:
        return "use --processes or --workers (threads), not both"
    if args.retries < 0 or args.retry_delay < 0:
        return "--retries and --retry-delay must not be negative"
    if args.network_limit is not None and args.network_limit < 1:
        return "--network-limit must be at least 1"
    overrides: dict[str, str] = {}
    for item in args.lane:
        test, equals, lane = item.rpartition("=")
        if not equals or not test or lane not in LANE_NAMES:
            return f"--lane expects TEST=cpu or TEST=network, not {item!r}"
        overrides[test] = lane
    factory = None
    if args.processes > 1:
        factory = RegistryFactory(
            tuple(args.replay), tuple(args.live), tuple(sorted((options or {}).items()))
        )
    return Scheduling(
        args.processes,
        factory,
        args.start_method,
        args.network_limit,
        RetryPolicy(args.retries + 1, args.retry_delay, max(10.0, args.retry_delay * 20)),
        overrides,
        local=bool(args.replay) and not args.live,
    )


def _run_per_record(
    dataset: Dataset,
    items: Sequence[Binding | Unable],
    registry: Registry,
    handle: IO[str],
    summary: RunSummary,
    accumulator: MeasureAccumulator,
    phase: str,
    scheduling: Scheduling,
    stats: RunStats,
    progress: Progress,
    amended: AmendedCsv | None,
    changes_out: IO[str] | None,
) -> None:
    """The debugging run: each Test called directly on every record, one Response object each.

    It shares no code with the chunked pipeline (``run/pipeline.py``), which makes it the
    reference the pipeline is compared with.
    """

    def on_result(result: RecordResult) -> None:
        progress.tick()
        summary.add_result(result)
        if amended:
            amended.write(result)
        if changes_out:
            write_changes(result.changes, changes_out)

    wanted = accumulator.wanted

    def tee() -> Iterable[RecordResponse]:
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
            if response.typed is not None and response.guid in wanted and response.phase == phase:
                accumulator.add(response.guid, response.typed, 1, response.record)
            yield response

    write_jsonl(tee(), handle)


def _run(
    args: argparse.Namespace,
    registry: Registry | None = None,
    provider_options: Mapping[str, Any] | None = None,
) -> int:
    registry = registry or discover()
    try:
        context = observe_context(build_context(args.replay, args.live, provider_options))
    except (ConfigurationError, ValueError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    if args.xlsx and not xlsx_available():
        print(
            "bdq-workbench: --xlsx needs openpyxl: pip install 'py-bdq-workbench[xlsx]'",
            file=sys.stderr,
        )
        return 2
    scheduling = _scheduling(args, provider_options)
    if isinstance(scheduling, str):
        print(f"bdq-workbench: {scheduling}", file=sys.stderr)
        return 2
    if args.workers < 1:
        print("bdq-workbench: --workers must be at least 1", file=sys.stderr)
        return 2
    registry = registry.bind(context)
    resolver = TermResolver()
    started = args.report_date or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    try:
        labels, measures = _select(registry, args.tests)
        parameters = parse_parameters(args.param, resolver)
        filters = tuple(RecordFilter.parse(f, resolver) for f in args.filter)
        plan = None
        if args.use_case:
            definitions = load_definitions([Path(f) for f in args.definitions])
            plan = build_plan(definitions, definitions.find_use_case(args.use_case), registry)
    except (KeyError, ValueError, LookupError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    if not labels and not measures and plan is None:
        print("bdq-workbench: no Tests selected; use --tests or --use-case", file=sys.stderr)
        return 2
    try:
        opened = _open(args, resolver)
    except (ValueError, OSError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    dataset = opened.dataset
    for note in opened.notes:
        print(f"note: {note}", file=sys.stderr)
    if args.save_view and opened.view is not None:
        save_view(opened.view, Path(args.save_view))
    if filters:
        dataset, filtered = dataset.filtered(filters)
        print(f"filters kept {filtered.kept} of {filtered.total} records", file=sys.stderr)
        for term in filtered.unknown_terms:
            print(f"warning: filter term {term} is not in the data", file=sys.stderr)
    markers = scan_markers(dataset)
    items, chosen = _plan_items(registry, plan, labels, dataset.terms, parameters, measures)
    try:
        registry.check_providers(context, [i.info.guid for i in items if isinstance(i, Binding)])
    except ConfigurationError as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    specs, warnings = plan_measures(chosen, registry, items)
    if args.preflight:
        print(_preflight(items, specs, warnings), end="")
        return 0
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    has_amendments = any(
        (i.info.kind if isinstance(i, Binding) else i.kind) == "Amendment" for i in items
    )
    phase = args.measure_phase or ("POST_AMENDMENT" if has_amendments else "PRE_AMENDMENT")
    accumulator = MeasureAccumulator(specs, registry, phase)
    bindings = tuple(i for i in items if isinstance(i, Binding))
    unable = tuple(i for i in items if isinstance(i, Unable))
    summary = RunSummary(dataset.name, bindings=bindings, unable=unable, markers=markers)

    _, amendments, cycle = split_items(items)
    if cycle:
        print(
            f"warning: Amendments with a dependency cycle keep their order: {cycle}",
            file=sys.stderr,
        )
    extra = [
        argument.term
        for item in amendments
        if isinstance(item, Binding)
        for argument in item.info.arguments
        if argument.role == "ActedUpon" and argument.term not in dataset.terms
    ]
    stack = ExitStack()
    with stack:
        handle = stack.enter_context(open(args.output, "w", encoding="utf-8", newline="\n"))  # noqa: SIM115
        changes_out = (
            stack.enter_context(open(args.changes, "w", encoding="utf-8", newline="\n"))  # noqa: SIM115
            if args.changes
            else None
        )
        amended = (
            AmendedCsv(
                stack.enter_context(open(args.amended_csv, "w", encoding="utf-8", newline="")),  # noqa: SIM115
                [*dataset.terms, *dict.fromkeys(extra)],
            )
            if args.amended_csv
            else None
        )

        stats = RunStats()
        progress = Progress(stats, sys.stderr, enabled=args.progress)
        if args.no_dedup and args.workers == 1 and args.processes == 1:
            _run_per_record(
                dataset,
                items,
                registry,
                handle,
                summary,
                accumulator,
                phase,
                scheduling,
                stats,
                progress,
                amended,
                changes_out,
            )
        else:
            options = PipelineOptions(
                measure_phase=phase,
                streamed=accumulator.wanted - accumulator.whole,
                whole=accumulator.whole,
                dedup=not args.no_dedup,
                amended_terms=amended.terms if amended else None,
                changes=changes_out is not None,
            )
            for chunk in stream(
                dataset,
                items,
                registry,
                options,
                workers=args.workers,
                scheduling=scheduling,
                stats=stats,
            ):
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
                progress.tick()
        progress.finish()
    summary.measures = accumulator.results()
    if args.measures:
        with open(args.measures, "w", encoding="utf-8", newline="\n") as out:
            for measure in summary.measures:
                out.write(json.dumps(asdict(measure), ensure_ascii=False) + "\n")
    if args.report or args.rdf or args.xlsx:
        info = ReportInfo(
            use_case=plan.use_case.name if plan else None,
            use_case_iri=plan.use_case.iri if plan else None,
            use_case_label=plan.use_case.label if plan else None,
            policies=[(p.kind, len(p.test_guids)) for p in plan.policies] if plan else (),
            filters=args.filter,
            parameters=parameters,
            warnings=[*opened.notes, *warnings],
            dataset_view=opened.view.describe() if opened.view is not None else None,
            measure_phase=phase.lower().replace("_", "-") if specs else None,
            provenance=build_provenance(
                started,
                Path(args.input),
                replay=args.replay,
                live=args.live,
                measure_phase=phase if specs else None,
                settings={"Input format": opened.format},
            ),
        )
        if args.report:
            suffix = Path(args.report).suffix.lower()
            render = (
                render_text
                if suffix == ".txt"
                else render_html
                if suffix in (".html", ".htm")
                else render_markdown
            )
            Path(args.report).write_text(render(summary, info), encoding="utf-8", newline="\n")
        if args.rdf:
            jsonld = Path(args.rdf).suffix.lower() in (".jsonld", ".json")
            rdf = render_jsonld(summary, info) if jsonld else render_turtle(summary, info)
            Path(args.rdf).write_text(rdf, encoding="utf-8", newline="\n")
        if args.xlsx:
            try:
                write_xlsx(
                    Path(args.xlsx),
                    summary,
                    info,
                    responses=Path(args.output),
                    dataset=dataset,
                    amended_csv=Path(args.amended_csv) if args.amended_csv else None,
                )
            except XlsxUnavailable as error:
                print(f"bdq-workbench: {error}", file=sys.stderr)
                return 2
    text = summary.text()
    if args.summary:
        Path(args.summary).write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


def main(
    argv: Sequence[str] | None = None,
    registry: Registry | None = None,
    provider_options: Mapping[str, Any] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="bdq-workbench", description="Run BDQ Tests on Darwin Core data."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser(
        "run", help="run Tests on a CSV/TSV file, Darwin Core Archive or Data Package"
    )
    run.add_argument(
        "input",
        help="CSV or TSV file with Darwin Core terms as headers, a Darwin Core Archive (zip or "
        "directory with meta.xml), or a Data Package (datapackage.json, directory or zip)",
    )
    run.add_argument(
        "--table",
        metavar="NAME",
        help="grain table of an archive or package (default: occurrences)",
    )
    run.add_argument(
        "--view",
        metavar="FILE",
        help="dataset view (YAML) joining related tables to the grain table",
    )
    run.add_argument(
        "--auto-view",
        action="store_true",
        help="join every table related to the grain table, mapping all their terms",
    )
    run.add_argument(
        "--join-policy",
        action="append",
        default=[],
        metavar="[TABLE=]POLICY",
        help="with --auto-view, what to do when a record has several rows in a joined table: "
        + ", ".join(p.value for p in JoinPolicy)
        + " (default first); repeatable",
    )
    run.add_argument("--save-view", metavar="FILE", help="write the dataset view used as YAML")
    run.add_argument(
        "--tests",
        action="append",
        default=[],
        metavar="LABEL[,LABEL]",
        help="Test labels or GUIDs; 'all' for every implemented SingleRecord Test and the "
        "Measures of those Tests",
    )
    run.add_argument("--use-case", metavar="NAME", help="Use Case whose Policies select the Tests")
    run.add_argument(
        "--definitions",
        action="append",
        default=[],
        metavar="FILE",
        help="RDF files of Use Cases and Policies instead of the packaged baseline",
    )
    run.add_argument(
        "--preflight",
        action="store_true",
        help="show the Tests and their binding to the data without running",
    )
    run.add_argument("-o", "--output", default="bdq-responses.jsonl", help="JSON Lines responses")
    run.add_argument("--changes", help="JSON Lines of each Amendment's proposed changes")
    run.add_argument("--amended-csv", help="CSV of the data after Amendments (canonical terms)")
    run.add_argument("--measures", help="JSON Lines of MultiRecord Measure results")
    run.add_argument(
        "--measure-phase",
        choices=["PRE_AMENDMENT", "POST_AMENDMENT"],
        help="which Responses Measures aggregate (default: post when Amendments run)",
    )
    run.add_argument(
        "--report",
        help="human-readable report: Markdown, plain text if .txt, HTML with charts if .html",
    )
    run.add_argument(
        "--rdf", help="RDF of the run, Use Case, Tests and Measures: Turtle, or JSON-LD if .jsonld"
    )
    run.add_argument("--xlsx", help="XLSX workbook (needs the xlsx extra)")
    run.add_argument(
        "--report-date",
        help="date text for the reports instead of the current time; with it, reports are "
        "reproducible byte for byte",
    )
    run.add_argument("--summary", help="also write the text summary to this file")
    run.add_argument(
        "--workers",
        type=int,
        default=1,
        metavar="N",
        help="threads running Tests (default 1); the output does not depend on it",
    )
    run.add_argument(
        "--processes",
        type=int,
        default=1,
        metavar="N",
        help="worker processes running Tests (default 1), each with its own provider "
        "context and caches; for CPU-bound Tests, where threads share one interpreter lock. "
        "The output does not depend on it. Not combined with --workers",
    )
    run.add_argument(
        "--start-method",
        choices=("fork", "spawn", "forkserver"),
        help="how --processes starts workers (default: the platform's)",
    )
    run.add_argument(
        "--network-limit",
        type=int,
        metavar="N",
        help="most concurrent calls of Tests that consult a provider (default: the workers); "
        "halved while providers fail, restored as they recover",
    )
    run.add_argument(
        "--retries",
        type=int,
        default=2,
        metavar="N",
        help="times a Test call is repeated, with exponential backoff, after a provider "
        "reported a service failure (default 2)",
    )
    run.add_argument(
        "--retry-delay",
        type=float,
        default=0.5,
        metavar="SECONDS",
        help="the first backoff, doubled each time with jitter (default 0.5)",
    )
    run.add_argument(
        "--lane",
        action="append",
        default=[],
        metavar="TEST=LANE",
        help="override a Test's resource lane (cpu or network) by label or GUID; repeatable. "
        "Tests that consult a provider are in the network lane by default",
    )
    run.add_argument(
        "--progress",
        action="store_true",
        help="report progress every few seconds and run statistics at the end, on standard error",
    )
    run.add_argument(
        "--no-dedup",
        action="store_true",
        help="run each Test on every record instead of once per distinct tuple of its inputs "
        "(for debugging and comparison; the output is the same)",
    )
    run.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="TERM=VALUE",
        help="Parameter value for every Test declaring it; repeatable",
    )
    run.add_argument(
        "--filter",
        action="append",
        default=[],
        metavar="TERM=V1|V2",
        help="keep records whose term equals one of the values; repeatable",
    )
    run.add_argument(
        "--replay",
        action="append",
        default=[],
        metavar="NAME=FILE",
        help="development only: answer provider NAME from a recorded file, strictly and with no "
        "network fallback; repeatable",
    )
    run.add_argument(
        "--live",
        action="append",
        default=[],
        metavar="NAME",
        help="use only the named cached live provider(s) (default: all standard providers; "
        "no network until a Test needs one); repeatable",
    )
    cases = commands.add_parser("use-cases", help="list the Use Cases and their Policy sizes")
    cases.add_argument("--definitions", action="append", default=[], metavar="FILE")
    inspect = commands.add_parser(
        "inspect", help="list the tables, row types and relationships of an archive or package"
    )
    inspect.add_argument("input")
    inspect.add_argument(
        "--counts", action="store_true", help="also count related rows per record (reads the data)"
    )
    suggest = commands.add_parser(
        "suggest-view", help="suggest a dataset view for an archive or package, as YAML"
    )
    suggest.add_argument("input")
    suggest.add_argument("--table", metavar="NAME", help="grain table (default: occurrences)")
    suggest.add_argument("--terms", metavar="T1,T2", help="map only these terms (default: all)")
    suggest.add_argument(
        "--join-policy",
        action="append",
        default=[],
        metavar="[TABLE=]POLICY",
        help="policy for joined tables with several rows per record (default: error, so the "
        "view must be edited before use on such data); repeatable",
    )
    suggest.add_argument("-o", "--output", metavar="FILE", help="write the view here, not stdout")
    args = parser.parse_args(argv)
    if args.command == "inspect":
        return _inspect(args)
    if args.command == "suggest-view":
        return _suggest_view(args)
    if args.command == "use-cases":
        return _use_cases(args)
    if args.command == "run":
        try:
            return _run(args, registry, provider_options)
        except BrokenProcessPool as error:
            print(f"bdq-workbench: a worker process died: {error}", file=sys.stderr)
            return 1
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
