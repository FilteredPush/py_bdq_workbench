"""The SingleRecord counting Measures counted over each record's own Responses in a real run.

Expected counts are computed from the per-record Responses the same run wrote.
"""

from collections import defaultdict

import pytest

from bdq_workbench.cli import main
from conformance import EXTRACT, FIXTURE, read_rows, replayed_selection
from test_real_measures import implemented_measures, jsonl, write_dataset

RECORDS = len(read_rows(EXTRACT))
REPLAY = f"gbif-vocabularies={FIXTURE}"
COUNTING = (
    "MEASURE_AMENDMENTS_PROPOSED",
    "MEASURE_VALIDATIONTESTS_COMPLIANT",
    "MEASURE_VALIDATIONTESTS_NOTCOMPLIANT",
    "MEASURE_VALIDATIONTESTS_PREREQUISITESNOTMET",
)
PREREQUISITES = ("INTERNAL_PREREQUISITES_NOT_MET", "EXTERNAL_PREREQUISITES_NOT_MET")


def run(tmp_path, tests, *extra):
    data = tmp_path / "data.csv"
    write_dataset(data, read_rows(EXTRACT))
    out, measures = tmp_path / "r.jsonl", tmp_path / "m.jsonl"
    argv = ["run", str(data), "--tests", tests, "--replay", REPLAY, "-o", str(out)]
    assert main([*argv, "--measures", str(measures), *extra]) == 0
    return jsonl(out), jsonl(measures)


def expected(responses, phase, label):
    """Per record the number of non-counting Responses of the phase matching the Measure."""
    kind, match = {
        "MEASURE_AMENDMENTS_PROPOSED": (
            "Amendment",
            lambda r: r["status"] in ("AMENDED", "FILLED_IN"),
        ),
        "MEASURE_VALIDATIONTESTS_COMPLIANT": ("Validation", lambda r: r["result"] == "COMPLIANT"),
        "MEASURE_VALIDATIONTESTS_NOTCOMPLIANT": (
            "Validation",
            lambda r: r["result"] == "NOT_COMPLIANT",
        ),
        "MEASURE_VALIDATIONTESTS_PREREQUISITESNOTMET": (
            "Validation",
            lambda r: r["status"] in PREREQUISITES,
        ),
    }[label]
    counts = defaultdict(int)
    for r in responses:
        if r["kind"] == kind and r["phase"] == phase:
            counts[r["record"]] += bool(match(r))
    return counts


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    return run(tmp_path_factory.mktemp("full"), replayed_selection())


def test_per_record_counts_equal_the_records_own_responses(full):
    responses, _ = full
    phases = {"MEASURE_AMENDMENTS_PROPOSED": ["AMENDMENT"]}
    for label in COUNTING:
        for phase in phases.get(label, ["PRE_AMENDMENT", "POST_AMENDMENT"]):
            got = {
                r["record"]: r["result"]
                for r in responses
                if r["label"] == label and r["phase"] == phase
            }
            assert len(got) == RECORDS, (label, phase)
            want = expected(responses, phase, label)
            assert got == {n: want[n] for n in range(1, RECORDS + 1)}, (label, phase)
    compliant = {
        r["result"]
        for r in responses
        if r["label"] == "MEASURE_VALIDATIONTESTS_COMPLIANT" and r["phase"] == "PRE_AMENDMENT"
    }
    assert max(compliant) > 1 and set(compliant) != {0}  # counted over several Tests per record


def test_counting_measures_are_per_record_not_multirecord(full):
    responses, measures = full
    rows = [r for r in responses if r["label"] in COUNTING]
    assert {r["kind"] for r in rows} == {"Measure"}
    assert all(isinstance(r["result"], int) and r["status"] == "RUN_HAS_RESULT" for r in rows)
    assert not {m["label"] for m in measures} & set(COUNTING)
    assert len(measures) == len(implemented_measures())


def test_only_tests_that_ran_are_counted(tmp_path):
    tests = (
        "VALIDATION_DCTYPE_STANDARD,MEASURE_VALIDATIONTESTS_COMPLIANT,MEASURE_AMENDMENTS_PROPOSED"
    )
    responses, _ = run(tmp_path, tests)
    ran = [r for r in responses if r["label"] == "VALIDATION_DCTYPE_STANDARD"]
    counts = {
        r["record"]: r["result"]
        for r in responses
        if r["label"] == "MEASURE_VALIDATIONTESTS_COMPLIANT"
    }
    assert counts == {r["record"]: int(r["result"] == "COMPLIANT") for r in ran}
    assert sum(counts.values()) > 0
    proposed = [r for r in responses if r["label"] == "MEASURE_AMENDMENTS_PROPOSED"]
    assert len(proposed) == RECORDS and {r["result"] for r in proposed} == {0}
    assert {r["phase"] for r in proposed} == {"PRE_AMENDMENT"}


def test_measure_alone_counts_zero_and_is_bound(tmp_path):
    responses, _ = run(tmp_path, "MEASURE_VALIDATIONTESTS_NOTCOMPLIANT")
    assert {r["result"] for r in responses} == {0}
    assert len(responses) == RECORDS


def test_report_lists_counting_measures_apart(tmp_path):
    report = tmp_path / "report.md"
    run(tmp_path, replayed_selection(), "--report", str(report), "--report-date", "2026-12-28")
    text = report.read_text(encoding="utf-8")
    assert "## Per-record counting Measures" in text
    assert "| MEASURE_AMENDMENTS_PROPOSED | AMENDMENT |" in text
    results = text.split("## Results by Test")[1].split("\n## ")[0]
    assert not [m for m in COUNTING if m in results]


def test_xlsx_has_a_sheet_for_counting_measures(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "r.xlsx"
    run(tmp_path, replayed_selection(), "--xlsx", str(path), "--report-date", "2026-12-28")
    book = openpyxl.load_workbook(path, read_only=True)
    assert "Record Measures" in book.sheetnames
    assert "MEASURE_AMENDMENTS_PROPOSED" not in {
        row[0] for row in book["Tests"].iter_rows(values_only=True)
    }


def test_only_response_counting_measures_are_counting():
    from bdq_qc.ffdq import discover

    from bdq_workbench.run.binding import is_counting_measure

    registry = discover()
    counting = {label for label in registry.labels() if is_counting_measure(registry.info(label))}
    assert "MEASURE_VALIDATIONTESTS_COMPLIANT" in counting
    assert "MEASURE_EVENTDATE_DURATIONINSECONDS" not in counting  # reads dwc:eventDate


def test_non_counting_measure_is_presented_like_a_test(tmp_path):
    label = "MEASURE_EVENTDATE_DURATIONINSECONDS"
    report, rdf = tmp_path / "r.md", tmp_path / "r.ttl"
    summary = tmp_path / "s.txt"
    run(
        tmp_path,
        f"{label},MEASURE_VALIDATIONTESTS_COMPLIANT,VALIDATION_OCCURRENCEID_NOTEMPTY",
        "--report",
        str(report),
        "--rdf",
        str(rdf),
        "--summary",
        str(summary),
        "--report-date",
        "2026-12-28",
    )
    text = summary.read_text(encoding="utf-8")
    top, _, counting = text.partition("Per-record counting Measures")
    assert f"{label} [" in top and "RUN_HAS_RESULT" in top.split(label)[1].splitlines()[0]
    assert label not in counting and "MEASURE_VALIDATIONTESTS_COMPLIANT [" in counting
    results = report.read_text(encoding="utf-8").split("## Results by Test")[1].split("\n## ")[0]
    assert label in results and "MEASURE_VALIDATIONTESTS_COMPLIANT" not in results
    assert f"{label} |" not in report.read_text(encoding="utf-8").split("Records by count")[1]
