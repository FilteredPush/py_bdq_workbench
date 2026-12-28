"""Throughput, speedup and memory at scale: per record, dedup, threads, processes (not a CI gate).

    python scripts/scale_benchmark.py [--records 100000] [--varied 0.2] [--reference 3000]
                                      [--workers 4] [--processes 4] [--cpu-ms 1]

Writes a synthetic Darwin Core CSV (values drawn column by column from the TG2 validation
extract with a Zipf-like weight, so a few values dominate and the tuples of the Tests recur;
``--varied`` of the records get a generated date, so some tuples are new) and runs
``bdq-workbench run --tests all`` over it end to end in a fresh process per configuration,
with the recorded vocabularies. For each run it reports wall time, records per second, the
peak resident memory of the largest process, and the SHA-256 of everything the run wrote
(the Responses and the summary), so identical output is checked rather than assumed.

The per-record serial run is too slow for the whole file: it runs on the first
``--reference`` records only, and is compared with the dedup run on those same records.
With ``--cpu-ms`` it also runs, in this process, a demonstration where every Test call burns
that much CPU first (what a heavy Test would cost), comparing serial, threads and processes.
All other configurations run on the whole file and are compared with the dedup serial run.
"""

import argparse
import csv
import hashlib
import os
import random
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXTRACT = ROOT / "tests" / "fixtures" / "tg2_validation_extract.csv"
FIXTURE = EXTRACT.with_name("gbif_vocabularies.json")
PREFIXES = ("dwc:", "dc:", "dcterms:")
DATE_COLUMNS = ("dwc:eventDate", "dwc:year", "dwc:month", "dwc:day", "dwc:startDayOfYear")
LAUNCH = "import sys; from bdq_workbench.cli import main; sys.exit(main(sys.argv[1:]))"


def generate(path: Path, count: int, varied: float, seed: int = 1) -> None:
    with open(EXTRACT, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    columns = [c for c in rows[0] if c.startswith(PREFIXES)]
    rng = random.Random(seed)
    pools = {}
    for column in columns:
        values = list(dict.fromkeys(r[column] for r in rows))
        rng.shuffle(values)
        pools[column] = (values, [1 / (rank + 1) for rank in range(len(values))])
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for number in range(count):
            record = {c: rng.choices(v, w)[0] for c, (v, w) in pools.items()}
            if rng.random() < varied:
                day = date(1850, 1, 1) + timedelta(days=rng.randrange(60000))
                record["dwc:eventDate"] = day.isoformat()
                record["dwc:year"], record["dwc:month"] = str(day.year), str(day.month)
                record["dwc:day"] = str(day.day)
                record["dwc:startDayOfYear"] = str(day.timetuple().tm_yday)
            record["dwc:occurrenceID"] = f"urn:bench:{number}"
            writer.writerow([record[c] for c in columns])


def selection() -> str:
    """The SingleRecord Tests the recorded vocabularies cover, and the Measures over them.

    Tests the library gains later that need other providers are left out, so the
    benchmark keeps measuring the same workload.
    """
    from bdq_qc.ffdq import discover, multirecord_measures

    registry = discover()
    infos = [registry.info(label) for label in registry.labels()]
    labels = [
        i.label
        for i in infos
        if i.resource_type == "SingleRecord" and set(i.providers) <= {"gbif-vocabularies"}
    ]
    guids = {i.guid for i in infos if i.label in labels}
    measures = [m.label for m in multirecord_measures() if m.aggregated_guid in guids]
    return ",".join([*labels, *measures])


def run(data: Path, extra: list[str]) -> dict[str, object]:
    command = [
        sys.executable,
        "-c",
        LAUNCH,
        "run",
        str(data),
        "--tests",
        selection(),
        "--replay",
        f"gbif-vocabularies={FIXTURE}",
        "-o",
        "/dev/stdout",
        *extra,
    ]
    digest, lines = hashlib.sha256(), 0
    start = time.perf_counter()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert process.stdout is not None
    while chunk := process.stdout.read(1 << 20):
        digest.update(chunk)
        lines += chunk.count(b"\n")
    _, status, usage = os.wait4(process.pid, 0)
    seconds = time.perf_counter() - start
    process.returncode = os.waitstatus_to_exitcode(status)
    return {
        "seconds": seconds,
        "exit": process.returncode,
        "lines": lines,
        "sha": digest.hexdigest(),
        "peak_mb": usage.ru_maxrss / 1024,  # kilobytes on Linux: the largest process of the tree
    }


def line(name: str, records: int, result: dict[str, object], base: float, same: bool) -> str:
    seconds = float(result["seconds"])  # type: ignore[arg-type]
    return (
        f"  {name:<28} {seconds:8.1f} s {records / seconds:9.0f} rec/s  x{base / seconds:6.2f}"
        f"  peak {float(result['peak_mb']):7.0f} MB  {result['lines']} lines"  # type: ignore[arg-type]
        f"  {'identical' if same else 'DIFFERENT'} ({str(result['sha'])[:10]})"
    )


class Heavy:
    """A registry whose Test calls burn ``seconds`` of CPU first: stands in for a CPU-heavy Test."""

    def __init__(self, registry, seconds):
        self._registry, self._seconds = registry, seconds

    def run_test(self, *args, **kwargs):
        end = time.perf_counter() + self._seconds
        while time.perf_counter() < end:
            pass
        return self._registry.run_test(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._registry, name)


class HeavyFactory:
    """Picklable: builds a worker's registry like the CLI does, then adds the CPU cost."""

    def __init__(self, seconds):
        self.seconds = seconds

    def __call__(self):
        from bdq_workbench.run import RegistryFactory

        return Heavy(RegistryFactory(replay=(f"gbif-vocabularies={FIXTURE}",))(), self.seconds)


def cpu_bound(data: Path, count: int, ms: float, processes: int) -> bool:
    """Dedup on one thread, 4 threads and processes with Tests that cost ``ms`` of CPU each."""
    from bdq_workbench.ingest import read_delimited
    from bdq_workbench.run import RegistryFactory, Scheduling, bind_test, execute
    from bdq_workbench.terms import TermResolver

    sub = data.with_name("cpu.csv")
    with open(data, encoding="utf-8") as src, open(sub, "w", encoding="utf-8") as dst:
        for number, text in enumerate(src):
            if number > count:
                break
            dst.write(text)
    heavy = Heavy(RegistryFactory(replay=(f"gbif-vocabularies={FIXTURE}",))(), ms / 1000)
    dataset = read_delimited(sub, TermResolver())
    labels = [
        label for label in heavy.labels() if heavy.info(label).resource_type == "SingleRecord"
    ]
    items = [bind_test(heavy.info(label), dataset.terms) for label in labels]
    print(f"\nCPU-bound Tests ({ms} ms each), first {count} records, dedup in every row:")
    configs = [
        ("serial", {}),
        (f"{processes} threads", {"workers": processes}),
        (f"{processes} processes", {"scheduling": Scheduling(processes, HeavyFactory(ms / 1000))}),
    ]
    base = reference = None
    ok = True
    for name, options in configs:
        start = time.perf_counter()
        out = list(execute(dataset, items, heavy, **options))
        seconds = time.perf_counter() - start
        base = base or seconds
        reference = reference or out
        same = out == reference
        ok &= same
        print(
            f"  {name:<20} {seconds:8.1f} s  x{base / seconds:5.2f}  "
            f"{'identical' if same else 'DIFFERENT'}"
        )
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--records", type=int, default=100_000)
    parser.add_argument("--varied", type=float, default=0.2, help="share of records with new dates")
    parser.add_argument(
        "--reference", type=int, default=3000, help="records for the per-record run"
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--processes", type=int, default=4)
    parser.add_argument("--cpu-ms", type=float, default=0.0, help="also run the CPU-bound demo")
    parser.add_argument("--cpu-records", type=int, default=2000)
    parser.add_argument("--only", nargs="*", help="skip configurations not named (dedup always)")
    args = parser.parse_args()
    ok = True
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as scratch:
        full, head = Path(scratch) / "full.csv", Path(scratch) / "head.csv"
        generate(full, args.records, args.varied)
        with open(full, encoding="utf-8") as src, open(head, "w", encoding="utf-8") as dst:
            for number, text in enumerate(src):
                if number > args.reference:
                    break
                dst.write(text)
        print(
            f"{args.records} records ({args.varied:.0%} with new dates), "
            f"{full.stat().st_size >> 20} MB CSV"
        )
        per_record = run(head, ["--no-dedup"])
        dedup_head = run(head, [])
        same = per_record["sha"] == dedup_head["sha"]
        ok &= same
        print(f"\nfirst {args.reference} records:")
        print(
            line(
                "per record (serial)",
                args.reference,
                per_record,
                float(per_record["seconds"]),
                True,
            )
        )
        print(line("dedup", args.reference, dedup_head, float(per_record["seconds"]), same))
        base = run(full, [])
        print(f"\nall {args.records} records, relative to dedup serial:")
        print(line("dedup (serial)", args.records, base, float(base["seconds"]), True))
        rate = args.reference / float(per_record["seconds"])
        print(f"  (per record would take about {args.records / rate:.0f} s at {rate:.0f} rec/s)")
        configs = {
            f"dedup + {args.workers} threads": ["--workers", str(args.workers)],
            **{
                f"dedup + {n} processes": ["--processes", str(n)]
                for n in sorted({2, args.processes})
            },
        }
        for name, extra in configs.items():
            if args.only is not None and not any(o in name for o in args.only):
                continue
            result = run(full, extra)
            same = result["sha"] == base["sha"] and result["exit"] == 0
            ok &= same
            print(line(name, args.records, result, float(base["seconds"]), same))
        if args.cpu_ms:
            ok &= cpu_bound(full, args.cpu_records, args.cpu_ms, args.processes)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
