import json
from collections.abc import Sequence
from typing import Annotated

import pytest
from bdq_qc.ffdq import (
    ActedUpon,
    CompletenessValue,
    ComplianceValue,
    DQResponse,
    Registry,
    ResultState,
    SourcedResponse,
    discover,
    measure,
)

from bdq_workbench.cli import main

BASIS = "ac2b7648-d5f9-48ca-9b07-8ad5879a2536"
COUNT = "b60c8c58-0137-4b6a-97e9-57d8ca5cf248"
QA = "c8c61535-ab1a-4ec6-b4e9-f5f02541d7d8"
V = "https://rs.tdwg.org/bdqtest/terms/version/{}-2026-11-17"


def _bare(responses):
    return [r.response if isinstance(r, SourcedResponse) else r for r in responses]


@measure(
    label="MULTIRECORD_MEASURE_COUNT_COMPLIANT_BASISOFRECORD_NOTEMPTY",
    guid=COUNT,
    version=V.format(COUNT),
    specification="fake for the workbench tests",
    resource_type="MultiRecord",
)
def count_compliant(
    responses: Annotated[
        Sequence[DQResponse[ComplianceValue]], ActedUpon("bdqffdq:Response", aggregates=BASIS)
    ],
) -> DQResponse[int]:
    seen.append(responses)
    n = sum(1 for r in _bare(responses) if r.result is ComplianceValue.COMPLIANT)
    return DQResponse(ResultState.RUN_HAS_RESULT, n)


@measure(
    label="MULTIRECORD_MEASURE_QA_BASISOFRECORD_NOTEMPTY",
    guid=QA,
    version=V.format(QA),
    specification="fake for the workbench tests",
    resource_type="MultiRecord",
)
def qa(
    responses: Annotated[
        Sequence[DQResponse[ComplianceValue]], ActedUpon("bdqffdq:Response", aggregates=BASIS)
    ],
) -> DQResponse[CompletenessValue]:
    ok = all(r.result is ComplianceValue.COMPLIANT for r in _bare(responses))
    return DQResponse(
        ResultState.RUN_HAS_RESULT,
        CompletenessValue.COMPLETE if ok else CompletenessValue.NOT_COMPLETE,
    )


seen: list[Sequence[DQResponse[ComplianceValue]]] = []


def validation_only() -> Registry:
    """The library implements these Measures now; the tests use fakes in their place."""
    reg = Registry()
    reg.register(discover()["VALIDATION_BASISOFRECORD_NOTEMPTY"])
    return reg


@pytest.fixture
def registry():
    seen.clear()
    reg = validation_only()
    reg.register(count_compliant)
    reg.register(qa)
    return reg


def write(tmp_path, text="basisOfRecord\nPreservedSpecimen\n\n \nFossilSpecimen\n"):
    path = tmp_path / "d.csv"
    path.write_text(text, encoding="utf-8")
    return path


TESTS = "VALIDATION_BASISOFRECORD_NOTEMPTY"
MEASURES = (
    "MULTIRECORD_MEASURE_COUNT_COMPLIANT_BASISOFRECORD_NOTEMPTY,"
    "MULTIRECORD_MEASURE_QA_BASISOFRECORD_NOTEMPTY"
)


def test_measures_receive_typed_responses_and_report(tmp_path, registry, capsys):
    out, measures, report = tmp_path / "o.jsonl", tmp_path / "m.jsonl", tmp_path / "r.md"
    argv = ["run", str(write(tmp_path)), "--tests", f"{TESTS},{MEASURES}", "-o", str(out)]
    argv += ["--measures", str(measures), "--report", str(report), "--report-date", "2026-12-28"]
    assert main(argv, registry=registry) == 0
    assert all(isinstance(r, SourcedResponse) for r in seen[0]) and len(seen[0]) == 2
    assert all(isinstance(r.response, DQResponse) for r in seen[0])
    # Streaming aggregation hands the library one Response per distinct outcome, not one per record.
    assert {r.test_guid for r in seen[0]} == {BASIS}
    rows = {json.loads(x)["label"]: json.loads(x) for x in measures.read_text().splitlines()}
    assert rows["MULTIRECORD_MEASURE_COUNT_COMPLIANT_BASISOFRECORD_NOTEMPTY"]["result"] == 2
    assert rows["MULTIRECORD_MEASURE_QA_BASISOFRECORD_NOTEMPTY"]["result"] == "NOT_COMPLETE"
    assert rows["MULTIRECORD_MEASURE_QA_BASISOFRECORD_NOTEMPTY"]["inputs"] == 4
    md = report.read_text()
    assert md.startswith("# BDQ data quality report: d.csv")
    assert "| Generated | 2026-12-28 |" in md
    assert "| Records | 4 |" in md
    assert "| VALIDATION_BASISOFRECORD_NOTEMPTY | BOUND | COMPLIANT: 2, NOT_COMPLIANT: 2 |" in md
    assert (
        "| MULTIRECORD_MEASURE_COUNT_COMPLIANT_BASISOFRECORD_NOTEMPTY | RUN_HAS_RESULT | 2 | 4 |"
        in md
    )
    assert "Warnings" not in md
    assert "Measures:" in capsys.readouterr().out


def test_text_report_matches_markdown_content(tmp_path, registry):
    md, txt = tmp_path / "r.md", tmp_path / "r.txt"
    base = [
        "run",
        str(write(tmp_path)),
        "--tests",
        f"{TESTS},{MEASURES}",
        "-o",
        str(tmp_path / "o"),
    ]
    base += ["--report-date", "x"]
    assert main([*base, "--report", str(md)], registry=registry) == 0
    assert main([*base, "--report", str(txt)], registry=registry) == 0
    text = txt.read_text()
    assert text.startswith("BDQ data quality report: d.csv\n=====")
    for needle in ("COMPLIANT: 2, NOT_COMPLIANT: 2", "Overview", "Measures"):
        assert needle in text and needle in md.read_text()


def test_measure_without_its_validation_warns_and_is_still_evaluated(tmp_path, registry, capsys):
    out = tmp_path / "o.jsonl"
    report = tmp_path / "r.md"
    argv = [
        "run",
        str(write(tmp_path)),
        "--tests",
        MEASURES,
        "-o",
        str(out),
        "--report",
        str(report),
    ]
    assert main(argv, registry=registry) == 0
    assert "selected without VALIDATION_BASISOFRECORD_NOTEMPTY" in capsys.readouterr().err
    assert seen[0] == []  # the library decides what an empty set means
    assert "## Warnings" in report.read_text()


def test_measure_without_implementation_is_unable_to_run(tmp_path):
    measures = tmp_path / "m.jsonl"
    argv = [
        "run",
        str(write(tmp_path)),
        "--tests",
        f"{TESTS},{MEASURES}",
        "-o",
        str(tmp_path / "o"),
    ]
    assert main([*argv, "--measures", str(measures)], registry=validation_only()) == 0
    rows = [json.loads(x) for x in measures.read_text().splitlines()]
    assert rows and all(r["status"] == "UNABLE_TO_RUN" for r in rows)


def test_measure_phase_option_selects_pre_amendment_responses(tmp_path, registry):
    out = tmp_path / "o.jsonl"
    argv = ["run", str(write(tmp_path)), "--tests", f"{TESTS},{MEASURES}", "-o", str(out)]
    argv += ["--measure-phase", "PRE_AMENDMENT"]
    assert main(argv, registry=registry) == 0
    assert len(seen[0]) == 2
