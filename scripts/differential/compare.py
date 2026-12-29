"""Compare normalized Responses of the Java workbench and this workbench.

Usage: compare.py JAVA_RESPONSES.txt PY_RESPONSES.jsonl [--ledger OUT.md]

Java: ``reports/bdq-report-responses.txt`` (tab separated). Python: the JSON Lines of
``bdq-workbench run``. Records are matched by occurrenceID: the Java ``recordId``
and the Python line ``occurrenceID`` read back from the input are both the dataset's
``o<N>`` ids, so the Python record number N maps to ``o<N>``.

Responses are keyed by (record, Test label, phase) and compared as normalized
(status, result): no result is the empty string; AMENDED and FILLED_IN results are
sorted ``term=value`` pairs. Comments, order and provenance are not compared.
Responses that either side could not obtain from a service
(EXTERNAL_PREREQUISITES_NOT_MET) are reported apart from the differences.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter

PAIR = re.compile(r"([A-Za-z]+:[A-Za-z]+)=")


def norm_amend(value: object) -> str:
    if isinstance(value, dict):
        return ";".join(sorted(f"{k}={v}" for k, v in value.items()))
    text = str(value or "")
    if text == "{}":
        return ""
    if text.startswith("{"):
        parts = PAIR.split(text.strip("{}"))
        pairs = [f"{parts[i]}={parts[i + 1].rstrip(', ')}" for i in range(1, len(parts) - 1, 2)]
        return ";".join(sorted(pairs))
    return text


def norm(status: str, result: object) -> tuple[str, str]:
    if status in {"AMENDED", "FILLED_IN"}:
        return status, norm_amend(result)
    return status, "" if result is None or str(result) == "{}" else str(result)


def _store(out, key, value, path: str) -> None:
    if key in out:
        raise ValueError(f"duplicate Response key {key} in {path}")
    out[key] = value


def read_java(path: str) -> dict[tuple[str, str, str], tuple[str, str]]:
    out: dict[tuple[str, str, str], tuple[str, str]] = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row["testType"] == "MEASURE" or row["recordId"] == "MULTIRECORD":
                continue
            key = (row["recordId"], row["testLabel"], row["phase"])
            amended = row["responseStatus"] in {"AMENDED", "FILLED_IN"}
            _store(
                out,
                key,
                norm(
                    row["responseStatus"],
                    row["amendments"] if amended else row["responseResult"],
                ),
                path,
            )
    return out


def read_py(path: str) -> dict[tuple[str, str, str], tuple[str, str]]:
    out: dict[tuple[str, str, str], tuple[str, str]] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            if d["kind"] in {"Measure", "MultiRecordMeasure"} or "record" not in d:
                continue
            key = (f"o{d['record']}", d["label"], d["phase"])
            _store(out, key, norm(d["status"], d.get("result")), path)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("java")
    ap.add_argument("python")
    ap.add_argument("--ledger")
    a = ap.parse_args()
    j, p = read_java(a.java), read_py(a.python)
    both = j.keys() & p.keys()
    ext = {k for k in both if "EXTERNAL_PREREQUISITES_NOT_MET" in (j[k][0], p[k][0])}
    diff = sorted(k for k in both - ext if j[k] != p[k])
    only_j = sorted(j.keys() - p.keys())
    only_p = sorted(p.keys() - j.keys())
    equal = len(both) - len(ext) - len(diff)
    print(f"java={len(j)} python={len(p)} common={len(both)} equal={equal}")
    print(f"external-unavailable={len(ext)} differences={len(diff)}")
    print(
        f"only java={len(only_j)} (tests: {len({k[1] for k in only_j})}); "
        f"only python={len(only_p)} (tests: {len({k[1] for k in only_p})})"
    )
    by_test = Counter(k[1] for k in diff)
    lines = []
    for t, n in sorted(by_test.items()):
        ex = next(k for k in diff if k[1] == t)
        lines.append(f"{t}: {n} (e.g. {ex[0]} {ex[2]}: java={j[ex]} python={p[ex]})")
    print("\n".join(lines))
    print("only in java:", sorted({k[1] for k in only_j}))
    print("only in python:", sorted({k[1] for k in only_p}))
    if a.ledger:
        with open(a.ledger, "w", encoding="utf-8") as f:
            for k in diff:
                f.write(f"{k[0]}\t{k[1]}\t{k[2]}\tjava={j[k]}\tpython={p[k]}\n")


if __name__ == "__main__":
    main()
