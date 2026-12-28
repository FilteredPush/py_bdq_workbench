"""Command line entry point."""

import argparse
import sys
from collections.abc import Mapping, Sequence
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

from bdq_qc.ffdq import Registry, discover

from . import __version__
from .app import (
    ProgressListener,
    RunRequest,
    Workbench,
    WorkbenchError,
    load_parameters,
    merge_parameters,
    parameter_table,
    parse_join_policies,
    save_parameters,
    select_tests,
    unknown_parameters,
)
from .ingest import (
    JoinPolicy,
    read_schema,
    relation_stats,
    save_view,
    suggest_view,
    view_to_yaml,
)
from .model import FilterSummary
from .policy import load_definitions
from .run import Progress, RunStats, build_context, parse_parameters
from .terms import TermResolver

_context = build_context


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
        default, per_table = parse_join_policies(args.join_policy)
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


def _use_cases(args: argparse.Namespace) -> int:
    definitions = load_definitions([Path(f) for f in args.definitions])
    for use_case in definitions.use_cases:
        policies = definitions.policies_for(use_case)
        sizes = ", ".join(f"{p.kind.removesuffix('Policy')}={len(p.test_guids)}" for p in policies)
        print(f"{use_case.name}\t{use_case.label}\t{sizes}")
    return 0


class _Console(ProgressListener):
    """What the command line says while a run goes on, on standard error."""

    def __init__(self, progress_enabled: bool) -> None:
        self.enabled = progress_enabled
        self.progress: Progress | None = None

    def phase_started(self, phase: str, total: int | None = None) -> None:
        pass

    def note(self, text: str) -> None:
        print(f"note: {text}", file=sys.stderr)

    def warning(self, text: str) -> None:
        print(f"warning: {text}", file=sys.stderr)

    def filtered(self, summary: FilterSummary) -> None:
        print(f"filters kept {summary.kept} of {summary.total} records", file=sys.stderr)

    def records_done(self, records: int, stats: RunStats) -> None:
        if self.progress is None:
            self.progress = Progress(stats, sys.stderr, enabled=self.enabled)
        self.progress.tick()

    def finished(self, cancelled: bool, stats: RunStats) -> None:
        if self.progress is None:
            self.progress = Progress(stats, sys.stderr, enabled=self.enabled)
        self.progress.finish()


def _request(args: argparse.Namespace) -> RunRequest:
    def path(text: str | None) -> Path | None:
        return Path(text) if text else None

    return RunRequest(
        input=Path(args.input),
        tests=args.tests,
        use_case=args.use_case,
        definitions=[Path(f) for f in args.definitions],
        param=args.param,
        parameters_file=path(args.parameters),
        filters=args.filter,
        exclude=args.exclude,
        skip_unbound=args.skip_unbound,
        table=args.table,
        view=path(args.view),
        auto_view=args.auto_view,
        join_policy=args.join_policy,
        save_view=path(args.save_view),
        output=Path(args.output),
        changes=path(args.changes),
        amended_csv=path(args.amended_csv),
        measures=path(args.measures),
        measure_phase=args.measure_phase,
        report=path(args.report),
        rdf=path(args.rdf),
        xlsx=path(args.xlsx),
        summary=path(args.summary),
        report_date=args.report_date,
        workers=args.workers,
        processes=args.processes,
        start_method=args.start_method,
        network_limit=args.network_limit,
        retries=args.retries,
        retry_delay=args.retry_delay,
        lane=args.lane,
        dedup=not args.no_dedup,
        replay=args.replay,
        live=args.live,
    )


def _run(
    args: argparse.Namespace,
    registry: Registry | None = None,
    provider_options: Mapping[str, Any] | None = None,
) -> int:
    workbench = Workbench(registry, provider_options)
    listener = _Console(args.progress)
    try:
        request = _request(args)
        if args.preflight:
            print(workbench.preflight(request, listener).text(), end="")
            return 0
        result = workbench.run(request, listener)
    except WorkbenchError as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    print(result.text, end="")
    return 0


def _parameters(args: argparse.Namespace, registry: Registry | None = None) -> int:
    registry = registry or discover()
    resolver = TermResolver()
    try:
        values = merge_parameters(
            load_parameters(Path(args.parameters), resolver) if args.parameters else {},
            parse_parameters(args.param, resolver),
        )
        labels, _ = select_tests(registry, args.tests) if args.tests else (None, [])
        rows = parameter_table(registry, labels, values)
        stray = unknown_parameters(values, registry, labels)
    except (ValueError, KeyError, LookupError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    if args.output:
        save_parameters(values, Path(args.output))
        print(f"wrote {args.output}: {len(values)} parameter value(s)", file=sys.stderr)
    for row in rows:
        defaults = "; ".join(f"{t}: {d}" for t, d in row.defaults.items())
        shown = row.value if row.value is not None else "(defaults)"
        print(f"{row.term}\t{shown}\t{defaults}")
    for term in stray:
        print(f"warning: no selected Test declares {term}", file=sys.stderr)
    return 0


def _run_test(
    args: argparse.Namespace,
    registry: Registry | None = None,
    provider_options: Mapping[str, Any] | None = None,
) -> int:
    workbench = Workbench(registry, provider_options)
    request = RunRequest(
        input=Path(args.input),
        param=args.param,
        parameters_file=Path(args.parameters) if args.parameters else None,
        filters=args.filter,
        table=args.table,
        view=Path(args.view) if args.view else None,
        auto_view=args.auto_view,
        join_policy=args.join_policy,
        replay=args.replay,
        live=args.live,
    )
    try:
        result = workbench.run_isolated(
            request, args.label, limit=args.limit, listener=_Console(False)
        )
    except WorkbenchError as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    print(f"{result.binding.label}: {result.binding.status.value}, {result.records} record(s)")
    for status, count in sorted(result.status_counts.items()):
        print(f"{status}\t{count}")
    for response in result.responses[: args.show]:
        print(f"record {response.record}\t{response.status}\t{response.result}\t{response.comment}")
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
        help="worker processes running Tests (default 1), for CPU-bound Tests, where threads "
        "share one interpreter lock; Tests that consult a provider stay in this process, with "
        "its one cache and request spacing. The output does not depend on it. "
        "Not combined with --workers",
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
        "--parameters",
        metavar="FILE",
        help="parameter file (YAML, see the parameters command); --param overrides its values",
    )
    run.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="LABEL[,LABEL]",
        help="leave these Tests out of the run (labels or GUIDs); repeatable",
    )
    run.add_argument(
        "--skip-unbound",
        action="store_true",
        help="leave out Tests none of whose input terms are in the data (preflight UNBOUND)",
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
        "network fallback; repeatable. Normal runs need no provider flags: each Test chooses "
        "its own source authority",
    )
    run.add_argument(
        "--live",
        action="append",
        default=[],
        metavar="NAME",
        help="development only: bind only the named cached live provider(s) as a strict context "
        "(without it each Test resolves its own live provider on first use); repeatable",
    )
    params = commands.add_parser(
        "parameters", help="list the Parameters Tests declare; read and write parameter files"
    )
    params.add_argument("--tests", action="append", default=[], metavar="LABEL[,LABEL]")
    params.add_argument("--parameters", metavar="FILE", help="parameter file to read")
    params.add_argument("--param", action="append", default=[], metavar="TERM=VALUE")
    params.add_argument("-o", "--output", metavar="FILE", help="write the values in force here")
    single = commands.add_parser(
        "run-test", help="run one Test alone on the data and show its Responses"
    )
    single.add_argument("input")
    single.add_argument("label", help="Test label or GUID")
    single.add_argument("--table", metavar="NAME")
    single.add_argument("--view", metavar="FILE")
    single.add_argument("--auto-view", action="store_true")
    single.add_argument("--join-policy", action="append", default=[], metavar="[TABLE=]POLICY")
    single.add_argument("--param", action="append", default=[], metavar="TERM=VALUE")
    single.add_argument("--parameters", metavar="FILE")
    single.add_argument("--filter", action="append", default=[], metavar="TERM=V1|V2")
    single.add_argument("--replay", action="append", default=[], metavar="NAME=FILE")
    single.add_argument("--live", action="append", default=[], metavar="NAME")
    single.add_argument("--limit", type=int, metavar="N", help="only the first N records")
    single.add_argument(
        "--show", type=int, default=10, metavar="N", help="Responses to list (default 10)"
    )
    gui = commands.add_parser(
        "gui", help="open the desktop GUI (needs tkinter and a display; same as bdq-workbench-gui)"
    )
    gui.add_argument("dataset", nargs="?", help="a dataset to open at start")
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
    if args.command == "gui":
        from .gui import main as gui_main

        return gui_main([args.dataset] if args.dataset else [])
    if args.command == "use-cases":
        return _use_cases(args)
    if args.command == "parameters":
        return _parameters(args, registry)
    if args.command == "run-test":
        try:
            return _run_test(args, registry, provider_options)
        except BrokenProcessPool as error:
            print(f"bdq-workbench: a worker process died: {error}", file=sys.stderr)
            return 1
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
