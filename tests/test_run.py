import json
from dataclasses import replace
from pathlib import Path

import pytest
from bdq_qc.ffdq import discover

from bdq_workbench.cli import main
from bdq_workbench.ingest import read_delimited
from bdq_workbench.run import BindingStatus, bind_test, execute, parse_parameters, summarize
from bdq_workbench.terms import TermResolver

REG = discover()
TEST = "VALIDATION_OCCURRENCEID_NOTEMPTY"
OTHER = "VALIDATION_BASISOFRECORD_NOTEMPTY"


def data(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "in.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_binding_statuses():
    info = REG.info(TEST)
    assert bind_test(info, ["dwc:occurrenceID"]).status is BindingStatus.BOUND
    unbound = bind_test(info, ["dwc:eventDate"])
    assert unbound.status is BindingStatus.UNBOUND
    assert unbound.missing_terms == ("dwc:occurrenceID",)
    two = replace(
        info,
        arguments=(*info.arguments, replace(info.arguments[0], name="b", term="dwc:country")),
    )
    assert bind_test(two, ["dwc:country"]).status is BindingStatus.PARTIAL
    with_parameter = bind_test(REG.info("VALIDATION_SEX_STANDARD"), ["dwc:sex"])
    assert with_parameter.unset_parameters == ("bdqval:sourceAuthority",)


def test_parse_parameters():
    assert parse_parameters(["bdqval:sourceAuthority=GBIF"]) == {"bdqval:sourceAuthority": "GBIF"}
    with pytest.raises(ValueError):
        parse_parameters(["nope"])


def test_execute_order_and_results(tmp_path):
    ds = read_delimited(data(tmp_path, "occurrenceID\nPeru\n\n \nChile\n"), TermResolver())
    bindings = (bind_test(REG.info(TEST), ds.terms),)
    out = list(execute(ds, bindings, REG))
    assert [r.record for r in out] == [1, 2, 3, 4]
    assert [r.result for r in out] == ["COMPLIANT", "NOT_COMPLIANT", "NOT_COMPLIANT", "COMPLIANT"]
    assert out[0].source.line == 2
    assert summarize("in.csv", bindings, out).by_test[TEST]["COMPLIANT"] == 2


def test_cli_run(tmp_path, capsys):
    path = data(tmp_path, "occurrenceID,basisOfRecord\nPeru,x\n,y\n")
    out = tmp_path / "out.jsonl"
    code = main(["run", str(path), "--tests", f"{TEST},{OTHER}", "-o", str(out)])
    assert code == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [(r["record"], r["label"], r["result"]) for r in rows] == [
        (1, TEST, "COMPLIANT"),
        (1, OTHER, "COMPLIANT"),
        (2, TEST, "NOT_COMPLIANT"),
        (2, OTHER, "COMPLIANT"),
    ]
    assert "Records: 2" in capsys.readouterr().out


def test_cli_errors(tmp_path, capsys):
    path = data(tmp_path, "occurrenceID\nPeru\n")
    assert main(["run", str(path), "--tests", "NO_SUCH_TEST"]) == 2
    assert main(["run", str(path)]) == 2
    assert "no Tests selected" in capsys.readouterr().err


def test_cli_filter_and_all(tmp_path, capsys):
    path = data(tmp_path, "occurrenceID\nPeru\nChile\n")
    out = tmp_path / "o.jsonl"
    assert (
        main(["run", str(path), "--tests", "all", "--filter", "occurrenceID=Peru", "-o", str(out)])
        == 0
    )
    assert {json.loads(x)["record"] for x in out.read_text().splitlines()} == {1}
    assert "kept 1 of 2" in capsys.readouterr().err
