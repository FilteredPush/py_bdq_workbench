"""W6: HTML, RDF and XLSX reports, synthetic-data markers and reproducibility."""

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Annotated

import pytest
from bdq_qc.ffdq import (
    ActedUpon,
    AmendmentValue,
    ComplianceValue,
    DQResponse,
    Registry,
    ResultState,
    amendment,
    validation,
)
from rdflib import Graph, URIRef
from rdflib.compare import isomorphic

from bdq_workbench import reporting
from bdq_workbench.cli import main
from bdq_workbench.ingest import read_delimited
from bdq_workbench.model import scan_markers
from bdq_workbench.report import ReportInfo
from bdq_workbench.run import MeasureResult, RunSummary, Unable
from bdq_workbench.terms import TermResolver
from conformance import replayed_selection

FIXTURES = Path(__file__).parent / "fixtures"
EXTRACT = FIXTURES / "tg2_validation_extract.csv"
REPLAY = f"gbif-vocabularies={FIXTURES / 'gbif_vocabularies.json'}"
V = "https://rs.tdwg.org/bdqtest/terms/version/{}-2026-01-01"
COUNTRY = "00000000-0000-0000-0000-000000000001"
FIX = "00000000-0000-0000-0000-000000000002"


@validation(
    label="VALIDATION_COUNTRY_STANDARD_FAKE",
    guid=COUNTRY,
    version=V.format(COUNTRY),
    specification="s",
)
def country_standard(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[ComplianceValue]:
    ok = country == "Peru"
    return DQResponse(
        ResultState.RUN_HAS_RESULT,
        ComplianceValue.COMPLIANT if ok else ComplianceValue.NOT_COMPLIANT,
    )


@amendment(label="AMENDMENT_COUNTRY_FIX_FAKE", guid=FIX, version=V.format(FIX), specification="s")
def country_fix(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[AmendmentValue]:
    if country == "peru":
        return DQResponse(ResultState.AMENDED, {"dwc:country": "Peru"})
    return DQResponse(ResultState.NOT_AMENDED)


REG = Registry([country_standard, country_fix])
FAKES = "VALIDATION_COUNTRY_STANDARD_FAKE,AMENDMENT_COUNTRY_FIX_FAKE"


def write_data(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "d.csv"
    path.write_text(text, encoding="utf-8")
    return path


def run_fakes(tmp_path: Path, data: Path, name: str, *extra: str) -> Path:
    out = tmp_path / f"{name}.jsonl"
    argv = ["run", str(data), "--tests", FAKES, "-o", str(out), "--report-date", "2026-12-28"]
    assert main([*argv, *extra], registry=REG) == 0
    return out


SYNTHETIC = "country,collectionCode,institutionCode\nperu,Synthetic Example,example.org\nPeru,,\n"


def test_marker_detection_counts_each_record_once(tmp_path):
    text = (
        "occurrenceID,collectionCode,collectionID,institutionCode,relationshipOfResource\n"
        "1,Synthetic Example,,example.org,\n"
        "2,,urn:uuid:1887c794-7291-4005-8eee-1afbe9d7814e,example.org,\n"
        "3,,,,source for modified example record\n"
        "4,,,EXAMPLE.ORG,\n"
        "5,herbarium,,museum,\n"
    )
    markers = scan_markers(read_delimited(write_data(tmp_path, text), TermResolver()))
    assert (markers.scanned, markers.synthetic, markers.modified) == (5, 1, 2)
    assert markers.example_institution == 1
    assert len(markers.samples) == 4
    assert "4 of 5 input records" in markers.summary_line()


def test_markers_head_every_report(tmp_path):
    data = write_data(tmp_path, SYNTHETIC)
    for suffix in (".md", ".txt", ".html"):
        report = tmp_path / f"r{suffix}"
        run_fakes(tmp_path, data, "o", "--report", str(report))
        text = report.read_text(encoding="utf-8")
        assert "do not use these results" in text
        assert text.index("do not use") < text.index("Overview")
    clean = write_data(tmp_path, "country\nPeru\n")
    run_fakes(tmp_path, clean, "o", "--report", str(report))
    assert "do not use these results" not in report.read_text(encoding="utf-8")


def test_html_is_self_contained_with_wellformed_charts(tmp_path):
    out = run_fakes(
        tmp_path, write_data(tmp_path, SYNTHETIC), "o", "--report", str(tmp_path / "r.html")
    )
    assert out.exists()
    html = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert "<script" not in html and "<link" not in html and "<img" not in html
    assert not re.search(r"\b(src|href)=|url\(|@import", html)
    charts = [part.split("</svg>")[0] + "</svg>" for part in html.split("<svg ")[1:]]
    assert len(charts) >= 4
    for chart in charts:
        ET.fromstring("<svg " + chart)
    assert "Outcomes by Test before amendment" in html
    assert "Outcomes by Test after amendment" in html
    assert "Changes applied by Amendment" in html
    assert "<footer>" in html and "Input SHA-256" in html.split("<footer>")[1]
    assert "Records needing attention" in html


def test_html_escapes_text():
    summary = RunSummary("a<b>.csv", unable=(Unable("T&T", "g", "v", "Validation", "<script>x"),))
    html = reporting.render_html(summary, ReportInfo())
    assert "<script>" not in html and "a&lt;b&gt;.csv" in html and "T&amp;T" in html


def test_reports_are_reproducible_from_the_same_run(tmp_path):
    data = write_data(tmp_path, SYNTHETIC)
    names = ("r.html", "r.ttl", "r.jsonld", "r.md")
    first, second = tmp_path / "a", tmp_path / "b"
    for folder in (first, second):
        folder.mkdir()
        run_fakes(
            tmp_path, data, "o", "--report", str(folder / "r.html"), "--rdf", str(folder / "r.ttl")
        )
        run_fakes(
            tmp_path, data, "o", "--report", str(folder / "r.md"), "--rdf", str(folder / "r.jsonld")
        )
    for n in names:
        assert (first / n).read_bytes() == (second / n).read_bytes()


def test_rdf_describes_run_tests_and_use_case(tmp_path):
    data = write_data(tmp_path, SYNTHETIC)
    run_fakes(tmp_path, data, "o", "--rdf", str(tmp_path / "r.ttl"))
    run_fakes(tmp_path, data, "o", "--rdf", str(tmp_path / "r.jsonld"))
    graph = Graph().parse(tmp_path / "r.ttl", format="turtle")
    assert isomorphic(graph, Graph().parse(tmp_path / "r.jsonld", format="json-ld"))
    test = URIRef(f"https://rs.tdwg.org/bdqtest/terms/{COUNTRY}")
    ffdq = "https://rs.tdwg.org/bdqffdq/terms/"
    assert (test, None, URIRef(ffdq + "Validation")) in graph
    assert (test, URIRef("http://purl.org/dc/terms/hasVersion"), URIRef(V.format(COUNTRY))) in graph
    counts = {
        (
            str(graph.value(n, URIRef(f"{WB}phase"))),
            str(graph.value(n, URIRef(f"{WB}outcome"))),
        ): int(graph.value(n, URIRef(f"{WB}count")))
        for n in graph.subjects(URIRef(f"{WB}forTest"), test)
    }
    assert counts == {
        ("PRE_AMENDMENT", "NOT_COMPLIANT"): 1,
        ("PRE_AMENDMENT", "COMPLIANT"): 1,
        ("POST_AMENDMENT", "COMPLIANT"): 2,
    }


WB = "https://github.com/FilteredPush/py_bdq_workbench/ns#"


def test_rdf_names_use_case_and_measures():
    info = ReportInfo(
        use_case="Alien-Species",
        use_case_iri="https://rs.tdwg.org/bdquc/terms/Alien-Species",
        use_case_label="Alien-Species",
        policies=[("ValidationPolicy", 3)],
        provenance={"Generated": "d", "Input SHA-256": "ab"},
    )
    measure = MeasureResult(
        "M", "mg", "https://v/M", "T", "PRE_AMENDMENT", 4, "RUN_HAS_RESULT", 3, ""
    )
    summary = RunSummary("d.csv", measures=[measure])
    graph = reporting.build_graph(summary, info)
    uc = URIRef("https://rs.tdwg.org/bdquc/terms/Alien-Species")
    assert (uc, None, URIRef("https://rs.tdwg.org/bdqffdq/terms/UseCase")) in graph
    values = {
        str(o)
        for o in graph.objects(None, URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#value"))
    }
    assert values == {"3"}


def test_xlsx_is_reproducible_and_complete(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    data = write_data(tmp_path, SYNTHETIC)
    paths = []
    for name in ("a", "b"):
        path = tmp_path / f"{name}.xlsx"
        run_fakes(
            tmp_path, data, name, "--xlsx", str(path), "--amended-csv", str(tmp_path / "f.csv")
        )
        paths.append(path)
    assert paths[0].read_bytes() == paths[1].read_bytes()
    book = openpyxl.load_workbook(paths[0], read_only=True)
    assert book.sheetnames == [
        "Summary",
        "Tests",
        "Measures",
        "Amendments",
        "Attention",
        "Validations",
        "Issues",
        "Amendment Responses",
        "Unresolved",
        "Initial Values",
        "Final Values",
    ]
    validations = list(book["Validations"].iter_rows(values_only=True))
    assert validations[0][3] == "Test" and len(validations) == 1 + 4
    final = list(book["Final Values"].iter_rows(values_only=True))
    assert final[1][1] == "Peru"
    summary = [r for r in book["Summary"].iter_rows(values_only=True) if r]
    assert any(r[0] == "WARNING" for r in summary)


def test_xlsx_text_is_never_a_formula(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    summary = RunSummary("d.csv", unable=(Unable("=1+1", "g", "v", "Validation", "@x\x01"),))
    path = tmp_path / "x.xlsx"
    reporting.write_xlsx(path, summary, ReportInfo())
    cell = next(openpyxl.load_workbook(path)["Tests"].iter_rows(min_row=2, max_row=2))[0]
    assert (cell.data_type, cell.value) == ("s", "=1+1")


def test_xlsx_row_cap_is_noted(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    data = write_data(tmp_path, "country\n" + "Peru\n" * 5)
    out = run_fakes(tmp_path, data, "o")
    path = tmp_path / "c.xlsx"
    reporting.write_xlsx(path, RunSummary("d"), ReportInfo(), responses=out, row_cap=3)
    rows = list(openpyxl.load_workbook(path)["Validations"].iter_rows(values_only=True))
    assert len(rows) == 1 + 3 + 1 and "Stopped at 3 rows" in rows[-1][0]


def test_xlsx_without_openpyxl_is_a_clean_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("bdq_workbench.app.workbench.xlsx_available", lambda: False)
    data = write_data(tmp_path, "country\nPeru\n")
    argv = ["run", str(data), "--tests", FAKES, "--xlsx", str(tmp_path / "x.xlsx")]
    assert main(argv, registry=REG) == 2
    assert "openpyxl" in capsys.readouterr().err
    assert not (tmp_path / "x.xlsx").exists()


def test_real_run_reports_are_reproducible_across_processes(tmp_path):
    outputs = []
    for seed in ("1", "2"):
        folder = tmp_path / seed
        folder.mkdir()
        cmd = [
            sys.executable,
            "-m",
            "bdq_workbench.cli",
            "run",
            str(EXTRACT),
            "--tests",
            replayed_selection(),
        ]
        cmd += ["--replay", REPLAY, "-o", str(folder / "o.jsonl"), "--report-date", "2026-12-28"]
        cmd += ["--report", str(folder / "r.html"), "--rdf", str(folder / "r.ttl")]
        cmd += ["--summary", str(folder / "s.txt")]
        if reporting.xlsx_available():
            cmd += ["--xlsx", str(folder / "r.xlsx")]
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        outputs.append(folder)
    for name in ("o.jsonl", "r.html", "r.ttl", "s.txt", "r.xlsx"):
        if (outputs[0] / name).exists() or name != "r.xlsx":
            assert (outputs[0] / name).read_bytes() == (outputs[1] / name).read_bytes()
    graph = Graph().parse(outputs[0] / "r.ttl", format="turtle")
    assert len(graph) > 1000
    assert json.loads((outputs[0] / "o.jsonl").read_text().splitlines()[0])["record"] == 1
