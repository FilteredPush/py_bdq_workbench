"""W5b: the library's real Measures through the workbench, on TG2 validation data.

Inputs derive from a pinned extract of the TG2 validation CSV (the rows of the
implemented SingleRecord Tests) and are answered by the strict GBIF vocabulary
fixture. Expected values are computed from the per-record Responses the run
wrote, not by the Measure code under test.
"""

import json
from collections import Counter

import pytest
from bdq_qc.ffdq import discover, multirecord_measures

from bdq_workbench.cli import main
from conformance import (
    DATA_PREFIXES,
    EXTRACT,
    FIXTURE,
    REFERENCE,
    compare,
    implemented_labels,
    normalize,
    read_rows,
    replayed_selection,
    run_workbench,
)

REPLAY = f"gbif-vocabularies={FIXTURE}"
LENIENT = "complete_if_all_compliant_or_internal_prerequisites_not_met"


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_dataset(path, rows):
    import csv

    columns = [c for c in rows[0] if c.startswith(DATA_PREFIXES)]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows([[r[c] for c in columns] for r in rows])


def implemented_measures():
    registry = discover()
    guids = {registry.info(label).guid for label in implemented_labels()}
    return [m for m in multirecord_measures() if m.aggregated_guid in guids]


@pytest.fixture(scope="module")
def mixed(tmp_path_factory):
    """Every extract row as one dataset; run with all Tests and their Measures."""
    work = tmp_path_factory.mktemp("mixed")
    data = work / "mixed.csv"
    write_dataset(data, read_rows(EXTRACT))
    out = {
        name: work / name for name in ("r.jsonl", "m.jsonl", "report.md", "r2.jsonl", "m2.jsonl")
    }
    argv = [
        "run",
        str(data),
        "--tests",
        replayed_selection(),
        "--replay",
        REPLAY,
        "--report-date",
        "2026-12-28",
    ]
    assert (
        main(
            [*argv, "-o", str(out["r.jsonl"]), "--measures", str(out["m.jsonl"])]
            + ["--report", str(out["report.md"])]
        )
        == 0
    )
    assert main([*argv, "-o", str(out["r2.jsonl"]), "--measures", str(out["m2.jsonl"])]) == 0
    return out


def test_all_selects_only_measures_of_implemented_tests(mixed):
    measures = jsonl(mixed["m.jsonl"])
    assert {m["label"] for m in measures} == {m.label for m in implemented_measures()}
    assert len(measures) == len(implemented_measures()) > 0


def test_real_measures_are_nonempty_and_match_the_responses(mixed):
    responses = jsonl(mixed["r.jsonl"])
    by_test = {}
    for r in responses:
        if r["phase"] == "POST_AMENDMENT":
            by_test.setdefault(r["label"], []).append(r)
    rules = {m.label: m for m in implemented_measures()}
    results = jsonl(mixed["m.jsonl"])
    assert any(
        Counter(r["result"] for r in v if r["status"] == "RUN_HAS_RESULT")["COMPLIANT"]
        for v in by_test.values()
    )  # the extract has compliant rows (per Test it depends on the library's clock)
    for measure in results:
        meta = rules[measure["label"]]
        seen = by_test[meta.aggregated_label]
        assert measure["phase"] == "POST_AMENDMENT"
        assert measure["inputs"] == len(seen) == len(read_rows(EXTRACT))
        counts = Counter((r["status"], r["result"]) for r in seen)
        compliant = counts[("RUN_HAS_RESULT", "COMPLIANT")]
        assert measure["status"] == "RUN_HAS_RESULT"
        if meta.rule == "count_compliant":
            assert measure["result"] == compliant
        else:
            ok = compliant + (
                counts[("INTERNAL_PREREQUISITES_NOT_MET", None)] if meta.rule == LENIENT else 0
            )
            assert measure["result"] == ("COMPLETE" if ok == len(seen) else "NOT_COMPLETE")


def test_a_fully_compliant_set_is_complete(tmp_path):
    rows = [
        r
        for r in read_rows(EXTRACT)
        if r["Label"] == "VALIDATION_DCTYPE_STANDARD" and r["Response.result"] == "COMPLIANT"
    ]
    assert rows
    data = tmp_path / "ok.csv"
    write_dataset(data, rows)
    tests = "VALIDATION_DCTYPE_STANDARD,MULTIRECORD_MEASURE_QA_DCTYPE_STANDARD"
    argv = ["run", str(data), "--tests", tests, "--replay", REPLAY]
    argv += ["--measures", str(tmp_path / "m.jsonl"), "-o", str(tmp_path / "r.jsonl")]
    assert main(argv) == 0
    (qa,) = jsonl(tmp_path / "m.jsonl")
    assert (qa["result"], qa["inputs"]) == ("COMPLETE", len(rows))


def test_workbench_reproduces_the_expected_responses_of_the_csv(tmp_path):
    rows = read_rows(EXTRACT)
    labels = sorted({r["Label"] for r in rows})
    actual = run_workbench(rows, labels, tmp_path)
    assert len(actual) == len(rows)
    wrong = [
        r["dataID"]
        for r in rows
        if actual[(r["dataID"], r["Label"])]
        != normalize(r["Response.status"], r["Response.result"])
    ]
    assert wrong == []


def test_matches_bdq_run_on_the_extract(tmp_path):
    total, differences = compare(EXTRACT, tmp_path)
    assert total == len(read_rows(EXTRACT))
    assert differences == []


@pytest.mark.skipif(not REFERENCE.exists(), reason="the BDQ reference validation CSV is absent")
def test_matches_bdq_run_on_the_reference_csv(tmp_path):
    total, differences = compare(REFERENCE, tmp_path)
    assert total >= len(read_rows(EXTRACT))
    assert differences == []


def test_two_runs_are_identical(mixed):
    assert mixed["r.jsonl"].read_bytes() == mixed["r2.jsonl"].read_bytes()
    assert mixed["m.jsonl"].read_bytes() == mixed["m2.jsonl"].read_bytes()


def test_report_shows_real_measure_results(mixed):
    report = mixed["report.md"].read_text(encoding="utf-8")
    assert "## Measures (Responses taken post-amendment)" in report
    rows = read_rows(EXTRACT)
    compliant = sum(
        r["label"] == "VALIDATION_BASISOFRECORD_NOTEMPTY"
        and r["result"] == "COMPLIANT"
        and r["phase"] == "POST_AMENDMENT"
        for r in jsonl(mixed["r.jsonl"])
    )
    count = "MULTIRECORD_MEASURE_COUNT_COMPLIANT_BASISOFRECORD_NOTEMPTY"
    assert f"| {count} | RUN_HAS_RESULT | {compliant} | {len(rows)} |" in report
    qa = "MULTIRECORD_MEASURE_QA_DCTYPE_STANDARD"
    assert f"| {qa} | RUN_HAS_RESULT | NOT_COMPLETE | {len(rows)} |" in report
    assert "Warnings" not in report
