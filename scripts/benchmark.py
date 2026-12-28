"""Speedup of deduplication and threads over the serial per-record run (not a CI gate).

    python scripts/benchmark.py [--repeat 8] [--workers 4] [--latency-ms 5]

Runs every implemented SingleRecord Test (Amendments and counting Measures included) over
the TG2 validation extract and over the same rows repeated in scrambled order, in each
configuration, checks that the Responses are identical to the serial per-record run and
prints the times. ``--latency-ms`` adds a sleep to every Test call to imitate Tests that
wait on an external service; without it the Tests are CPU-bound Python and threads share
one interpreter lock, so expect little gain from ``--workers``.
"""

import argparse
import csv
import sys
import tempfile
import time
from pathlib import Path

from bdq_qc.ffdq import discover

from bdq_workbench.cli import _context
from bdq_workbench.ingest import read_delimited
from bdq_workbench.run import bind_test, execute
from bdq_workbench.terms import TermResolver

EXTRACT = (
    Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "tg2_validation_extract.csv"
)
FIXTURE = EXTRACT.with_name("gbif_vocabularies.json")
PREFIXES = ("dwc:", "dc:", "dcterms:")


class Slow:
    """The registry with a delay before every Test call."""

    def __init__(self, registry, seconds):
        self._registry, self._seconds = registry, seconds

    def run_test(self, *args, **kwargs):
        time.sleep(self._seconds)
        return self._registry.run_test(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._registry, name)


def write(path, rows):
    columns = [c for c in rows[0] if c.startswith(PREFIXES)]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows([[r[c] for c in columns] for r in rows])


def timed(dataset, items, registry, **options):
    start = time.perf_counter()
    out = list(execute(dataset, items, registry, **options))
    return time.perf_counter() - start, out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repeat", type=int, default=8, help="times the extract is repeated")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--latency-ms", type=float, default=0.0)
    args = parser.parse_args()
    with open(EXTRACT, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    datasets = {"tg2-extract": rows}
    n = len(rows)
    datasets[f"repeated x{args.repeat}"] = [rows[(i * 7) % n] for i in range(n * args.repeat)]
    registry = discover().bind(_context([f"gbif-vocabularies={FIXTURE}"], []))
    if args.latency_ms:
        registry = Slow(registry, args.latency_ms / 1000)
    configs = [
        ("per record (serial)", {"workers": 1, "dedup": False}),
        ("dedup", {"workers": 1, "dedup": True}),
        (f"{args.workers} threads", {"workers": args.workers, "dedup": False}),
        (f"dedup + {args.workers} threads", {"workers": args.workers, "dedup": True}),
    ]
    labels = [
        label for label in registry.labels() if registry.info(label).resource_type == "SingleRecord"
    ]
    ok = True
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as scratch:
        for name, data in datasets.items():
            path = Path(scratch) / "data.csv"
            write(path, data)
            dataset = read_delimited(path, TermResolver())
            items = [bind_test(registry.info(label), dataset.terms) for label in labels]
            print(f"\n{name}: {len(data)} records, {len(items)} Tests")
            base = None
            for config, options in configs:
                seconds, out = timed(dataset, items, registry, **options)
                base = base or (seconds, out)
                same = out == base[1]
                ok &= same
                print(
                    f"  {config:<24} {seconds:8.2f} s  x{base[0] / seconds:5.2f}"
                    f"  {len(out)} Responses  {'identical' if same else 'DIFFERENT'}"
                )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
