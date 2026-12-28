import csv
import json
from typing import Annotated

from bdq_qc.ffdq import (
    ActedUpon,
    AmendmentValue,
    ComplianceValue,
    Consulted,
    DQResponse,
    Registry,
    ResultState,
    amendment,
    validation,
)

from bdq_workbench.cli import main
from bdq_workbench.ingest import read_delimited
from bdq_workbench.run import (
    bind_test,
    execute,
    split_items,
)
from bdq_workbench.run.phases import order_amendments
from bdq_workbench.terms import TermResolver

V = "https://rs.tdwg.org/bdqtest/terms/version/{}-2026-01-01"


def meta(label: str, guid: str) -> dict[str, str]:
    return {"label": label, "guid": guid, "version": V.format(guid), "specification": "s"}


@validation(**meta("VALIDATION_COUNTRY_STANDARD_FAKE", "00000000-0000-0000-0000-000000000001"))
def country_standard(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[ComplianceValue]:
    ok = country == "Peru"
    return DQResponse(
        ResultState.RUN_HAS_RESULT,
        ComplianceValue.COMPLIANT if ok else ComplianceValue.NOT_COMPLIANT,
    )


@amendment(**meta("AMENDMENT_COUNTRY_FIX_FAKE", "00000000-0000-0000-0000-000000000002"))
def country_fix(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[AmendmentValue]:
    if country == "peru":
        return DQResponse(ResultState.AMENDED, {"dwc:country": "Peru"})
    return DQResponse(ResultState.NOT_AMENDED)


@amendment(**meta("AMENDMENT_COUNTRY_OTHER_FAKE", "00000000-0000-0000-0000-000000000003"))
def country_other(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[AmendmentValue]:
    if country in ("peru", "Peru"):
        return DQResponse(ResultState.AMENDED, {"dwc:country": "PERU"})
    return DQResponse(ResultState.NOT_AMENDED)


@amendment(**meta("AMENDMENT_CODE_FROM_COUNTRY_FAKE", "00000000-0000-0000-0000-000000000004"))
def code_from_country(
    country: Annotated[str | None, Consulted("dwc:country")],
    code: Annotated[str | None, ActedUpon("dwc:countryCode")],
) -> DQResponse[AmendmentValue]:
    if country == "Peru" and not code:
        return DQResponse(ResultState.FILLED_IN, {"dwc:countryCode": "PE"})
    return DQResponse(ResultState.NOT_AMENDED)


REG = Registry([country_standard, country_fix, country_other, code_from_country])


def items(registry, labels, terms):
    return tuple(bind_test(registry.info(label), terms) for label in labels)


def load(tmp_path, text):
    path = tmp_path / "d.csv"
    path.write_text(text, encoding="utf-8")
    return read_delimited(path, TermResolver())


def test_dependency_order_puts_the_changer_first():
    terms = ["dwc:country", "dwc:countryCode"]
    bound = items(REG, ["AMENDMENT_CODE_FROM_COUNTRY_FAKE", "AMENDMENT_COUNTRY_FIX_FAKE"], terms)
    ordered, cycle = order_amendments(bound)
    assert [b.label for b in ordered] == [
        "AMENDMENT_COUNTRY_FIX_FAKE",
        "AMENDMENT_CODE_FROM_COUNTRY_FAKE",
    ]
    assert cycle == []


def test_symmetric_dependencies_keep_the_given_order():
    bound = items(
        REG, ["AMENDMENT_COUNTRY_OTHER_FAKE", "AMENDMENT_COUNTRY_FIX_FAKE"], ["dwc:country"]
    )
    ordered, _ = order_amendments(bound)
    assert [b.label for b in ordered] == [
        "AMENDMENT_COUNTRY_OTHER_FAKE",
        "AMENDMENT_COUNTRY_FIX_FAKE",
    ]


def test_phases_amendment_chain_and_post_validation(tmp_path):
    ds = load(tmp_path, "country,countryCode\nperu,\nPeru,\nChile,CL\n")
    labels = [
        "AMENDMENT_CODE_FROM_COUNTRY_FAKE",
        "VALIDATION_COUNTRY_STANDARD_FAKE",
        "AMENDMENT_COUNTRY_FIX_FAKE",
    ]
    results = []
    out = list(execute(ds, items(REG, labels, ds.terms), REG, results.append))
    first = [
        (r.phase, r.label, r.result if isinstance(r.result, str) else r.status)
        for r in out
        if r.record == 1
    ]
    assert first == [
        ("PRE_AMENDMENT", "VALIDATION_COUNTRY_STANDARD_FAKE", "NOT_COMPLIANT"),
        ("AMENDMENT", "AMENDMENT_COUNTRY_FIX_FAKE", "AMENDED"),
        ("AMENDMENT", "AMENDMENT_CODE_FROM_COUNTRY_FAKE", "FILLED_IN"),
        ("POST_AMENDMENT", "VALIDATION_COUNTRY_STANDARD_FAKE", "COMPLIANT"),
    ]
    assert results[0].final["dwc:country"] == "Peru"
    assert results[0].final["dwc:countryCode"] == "PE"
    assert results[0].initial["dwc:country"] == "peru"
    assert results[2].final == results[2].initial
    assert len(out) == 4 * 3
    reused = [r for r in out if r.record == 3 and r.phase == "POST_AMENDMENT"]
    assert reused[0].result == "NOT_COMPLIANT"


def test_conflicting_proposal_is_reported_not_applied(tmp_path):
    ds = load(tmp_path, "country\nperu\n")
    labels = ["AMENDMENT_COUNTRY_FIX_FAKE", "AMENDMENT_COUNTRY_OTHER_FAKE"]
    results = []
    list(execute(ds, items(REG, labels, ds.terms), REG, results.append))
    changes = results[0].changes
    assert [(c.label, c.new, c.applied) for c in changes] == [
        ("AMENDMENT_COUNTRY_FIX_FAKE", "Peru", True),
        ("AMENDMENT_COUNTRY_OTHER_FAKE", "PERU", False),
    ]
    assert changes[1].earlier == "AMENDMENT_COUNTRY_FIX_FAKE"
    assert results[0].final["dwc:country"] == "Peru"


def test_no_amendments_means_a_single_phase(tmp_path):
    ds = load(tmp_path, "country\nPeru\n")
    out = list(execute(ds, items(REG, ["VALIDATION_COUNTRY_STANDARD_FAKE"], ds.terms), REG))
    assert [r.phase for r in out] == ["PRE_AMENDMENT"]
    checks, amendments, _ = split_items(items(REG, ["VALIDATION_COUNTRY_STANDARD_FAKE"], ds.terms))
    assert len(checks) == 1 and amendments == []


def test_cli_outputs_amended_csv_changes_and_summary(tmp_path, capsys):
    data = tmp_path / "d.csv"
    data.write_text("country\nperu\nChile\n", encoding="utf-8")
    out, amended, changes = tmp_path / "o.jsonl", tmp_path / "a.csv", tmp_path / "c.jsonl"
    labels = ",".join(
        [
            "VALIDATION_COUNTRY_STANDARD_FAKE",
            "AMENDMENT_COUNTRY_FIX_FAKE",
            "AMENDMENT_CODE_FROM_COUNTRY_FAKE",
        ]
    )
    argv = ["run", str(data), "--tests", labels, "-o", str(out), "--changes", str(changes)]
    argv += ["--amended-csv", str(amended)]
    assert main(argv, registry=REG) == 0
    rows = list(csv.reader(amended.open(encoding="utf-8")))
    assert rows == [
        ["dwc:country", "dwc:countryCode"],
        ["Peru", "PE"],
        ["Chile", ""],
    ]
    recorded = [json.loads(x) for x in changes.read_text().splitlines()]
    assert [(c["record"], c["term"], c["new"]) for c in recorded] == [
        (1, "dwc:country", "Peru"),
        (1, "dwc:countryCode", "PE"),
    ]
    text = capsys.readouterr().out
    assert "2 changes applied in 1 records" in text
    assert "after amendment: COMPLIANT=1, NOT_COMPLIANT=1" in text
