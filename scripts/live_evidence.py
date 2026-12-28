"""Live-authority evidence for the NAME Tests (not a CI gate; needs the network).

    python scripts/live_evidence.py --fetch FILE      # GBIF specimen records as a Darwin Core CSV
    python scripts/live_evidence.py run FILE [bdq-workbench run options]

``--fetch`` samples 100 preserved-specimen records each of Aves (classKey 212) and Mammalia (359)
from Australia through the public GBIF occurrence API (real records; their licences vary, so the
file is not stored in the repository). ``run`` is ``bdq-workbench run`` with the cached live
providers and a counting transport, and then reports what left the process: provider calls
against HTTP requests (cache and single-flight), duplicates, the statuses, the latency, the
spacing of requests per host (the Catalogue of Life provider paces itself to one a second) and
the peak number of concurrent callers.
"""

import collections
import csv
import json
import logging
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from bdq_qc.providers import http

from bdq_workbench.cli import main

TERMS = (  # noqa: SIM905
    "occurrenceID basisOfRecord scientificName taxonRank scientificNameAuthorship kingdom phylum "
    "class order family genus specificEpithet eventDate year month day country countryCode "
    "decimalLatitude decimalLongitude geodeticDatum coordinateUncertaintyInMeters "
    "minimumElevationInMeters maximumElevationInMeters locality stateProvince dateIdentified "
    "occurrenceStatus establishmentMeans typeStatus sex"
).split()


def fetch(path: str) -> int:
    rows: list[dict[str, str]] = []
    for class_key in (212, 359):
        query = urllib.parse.urlencode(
            {
                "classKey": class_key,
                "limit": 100,
                "offset": 0,
                "basisOfRecord": "PRESERVED_SPECIMEN",
                "country": "AU",
            }
        )
        url = f"https://api.gbif.org/v1/occurrence/search?{query}"
        with urllib.request.urlopen(url, timeout=60) as reply:
            results = json.load(reply)["results"]
        for record in results:
            row = {f"dwc:{t}": str(record.get(t) or "") for t in TERMS}
            row["dwc:occurrenceID"] = str(record.get("occurrenceID") or record.get("key"))
            rows.append(row)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def run(argv: list[str]) -> int:
    lock = threading.Lock()
    sent: list[str] = []
    starts: dict[str, list[float]] = collections.defaultdict(list)
    status: collections.Counter[tuple[str, Any]] = collections.Counter()
    latency: list[float] = []
    calls: collections.Counter[str] = collections.Counter()
    active = {"now": 0, "max": 0}
    logs: list[str] = []

    def transport(request: Any, timeout: float) -> Any:
        host = request.url.split("/")[2]
        began = time.monotonic()
        with lock:
            starts[host].append(began)
            sent.append(request.key)
        try:
            reply = http.urllib_transport(request, timeout)
        except Exception as error:
            with lock:
                status[(host, type(error).__name__)] += 1
            raise
        with lock:
            status[(host, reply.status)] += 1
            latency.append(time.monotonic() - began)
        return reply

    original = http.HttpProvider.fetch

    def counted(self: Any, request: Any) -> Any:
        with lock:
            calls[self.authority] += 1
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        try:
            return original(self, request)
        finally:
            with lock:
                active["now"] -= 1

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            logs.append(record.getMessage()[:200])

    http.HttpProvider.fetch = counted  # type: ignore[method-assign]
    logging.getLogger("bdq_qc").addHandler(Collect())
    began = time.monotonic()
    code = main(["run", *argv], provider_options={"transport": transport})
    print(f"exit {code}, wall {time.monotonic() - began:.1f} s")
    print("provider calls", dict(calls), "total", sum(calls.values()))
    distinct = len(set(sent))
    print(f"HTTP requests {len(sent)}, distinct {distinct}, duplicates {len(sent) - distinct}")
    print("max concurrent callers", active["max"])
    print("statuses", {f"{h} {s}": n for (h, s), n in sorted(status.items(), key=str)})
    if latency:
        ordered = sorted(latency)
        print(
            f"latency s: median {ordered[len(ordered) // 2]:.2f} "
            f"p95 {ordered[int(len(ordered) * 0.95)]:.2f} max {ordered[-1]:.2f}"
        )
    for host, times in starts.items():
        gaps = sorted(b - a for a, b in zip(times, times[1:], strict=False))
        if gaps:
            median = gaps[len(gaps) // 2]
            print(f"{host}: {len(times)} requests, min gap {gaps[0]:.2f} s, median {median:.2f} s")
    print("warnings logged", len(logs), logs[:5])
    return code


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fetch":
        print(fetch(sys.argv[2]), "records")
        raise SystemExit(0)
    if len(sys.argv) > 2 and sys.argv[1] == "run":
        raise SystemExit(run(sys.argv[2:]))
    raise SystemExit(__doc__)
