"""Command line entry point."""

import argparse
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from bdq_qc.ffdq import Context, Provider, Registry, discover
from bdq_qc.providers import CachedProvider, HttpProvider, ReplayProvider

from . import __version__
from .ingest import read_delimited
from .model import RecordFilter
from .run import RecordResponse, RunSummary, bind_test, execute, parse_parameters, write_jsonl
from .terms import TermResolver


def _with_providers(registry: Registry, replay: Sequence[str], live: Sequence[str]) -> Registry:
    if not replay and not live:
        return registry
    providers: dict[str, Provider] = {}
    for item in replay:
        name, separator, path = item.partition("=")
        if not separator or not name or not path:
            raise ValueError(f"--replay expects NAME=FILE, not {item!r}")
        providers[name] = ReplayProvider.from_file(path)
    for name in live:
        providers[name] = CachedProvider(HttpProvider(name, "live"))
    return registry.bind(Context(providers))


def _select(registry: Registry, requested: Sequence[str]) -> list[str]:
    """Test labels or GUIDs, comma-separated or repeated; ``all`` is every SingleRecord Test."""
    names = [n.strip() for item in requested for n in item.split(",") if n.strip()]
    chosen: list[str] = []
    for name in names:
        if name == "all":
            chosen += [
                label
                for label in registry.labels()
                if registry.info(label).resource_type == "SingleRecord"
            ]
            continue
        info = registry.info(name)  # unknown names raise
        if info.resource_type != "SingleRecord":
            raise ValueError(f"{info.label} is a {info.resource_type} Test; not supported yet")
        chosen.append(info.label)
    return list(dict.fromkeys(chosen))


def _run(args: argparse.Namespace, registry: Registry | None = None) -> int:
    registry = registry or discover()
    registry = _with_providers(registry, args.replay, args.live)
    resolver = TermResolver()
    try:
        labels = _select(registry, args.tests)
        parameters = parse_parameters(args.param, resolver)
        filters = tuple(RecordFilter.parse(f, resolver) for f in args.filter)
    except (KeyError, ValueError, LookupError) as error:
        print(f"bdq-workbench: {error}", file=sys.stderr)
        return 2
    if not labels:
        print("bdq-workbench: no Tests selected; use --tests", file=sys.stderr)
        return 2
    path = Path(args.input)
    dataset = read_delimited(path, resolver)
    if filters:
        dataset, filtered = dataset.filtered(filters)
        print(f"filters kept {filtered.kept} of {filtered.total} records", file=sys.stderr)
        for term in filtered.unknown_terms:
            print(f"warning: filter term {term} is not in the data", file=sys.stderr)
    bindings = tuple(bind_test(registry.info(label), dataset.terms, parameters) for label in labels)
    responses: Iterable[RecordResponse] = execute(dataset, bindings, registry)
    summary = RunSummary(dataset.name, bindings=bindings)

    def tee() -> Iterable[RecordResponse]:
        for response in responses:
            summary.add(response)
            yield response

    with open(args.output, "w", encoding="utf-8", newline="\n") as handle:
        write_jsonl(tee(), handle)
    text = summary.text()
    if args.summary:
        Path(args.summary).write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


def main(argv: Sequence[str] | None = None, registry: Registry | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bdq-workbench", description="Run BDQ Tests on Darwin Core data."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("run", help="run Tests on a CSV/TSV file of Darwin Core terms")
    run.add_argument("input", help="CSV or TSV file; headers are Darwin Core terms")
    run.add_argument(
        "--tests",
        action="append",
        default=[],
        metavar="LABEL[,LABEL]",
        help="Test labels or GUIDs; 'all' for every implemented SingleRecord Test",
    )
    run.add_argument("-o", "--output", default="bdq-responses.jsonl", help="JSON Lines responses")
    run.add_argument("--summary", help="also write the text summary to this file")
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
        help="answer provider NAME from a recorded file; repeatable",
    )
    run.add_argument(
        "--live",
        action="append",
        default=[],
        metavar="NAME",
        help="answer provider NAME from the live service; repeatable",
    )
    args = parser.parse_args(argv)
    if args.command == "run":
        return _run(args, registry)
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
