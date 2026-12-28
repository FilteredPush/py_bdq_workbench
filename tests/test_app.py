"""The application facade: listener, cancellation, parameter files, builders, isolated runs."""

import json
import threading
from pathlib import Path

import pytest

from archives import event_archive, zipped
from bdq_workbench.app import (
    CancellationToken,
    FilterBuilder,
    ProgressListener,
    RecordingListener,
    RunRequest,
    ViewBuilder,
    Workbench,
    WorkbenchError,
    distinct_values,
    load_parameters,
    parameter_table,
    parameters_from_text,
    save_parameters,
    schema_outline,
    unknown_parameters,
)
from bdq_workbench.cli import main
from bdq_workbench.ingest import JoinPolicy, load_view, read_schema

TEST = "VALIDATION_OCCURRENCEID_NOTEMPTY"
SEX = "VALIDATION_SEX_STANDARD"
EVENT_DATE = "VALIDATION_EVENTDATE_NOTEMPTY"
ROWS = 7


def csv_file(tmp_path: Path, rows: int = ROWS) -> Path:
    path = tmp_path / "in.csv"
    lines = ["occurrenceID,sex"] + [
        f"{'' if i % 3 == 0 else 'o' + str(i)},male" for i in range(rows)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def request(tmp_path: Path, **changes) -> RunRequest:
    fields = {"input": csv_file(tmp_path), "tests": [TEST], "output": tmp_path / "r.jsonl"}
    return RunRequest(**{**fields, **changes})


def test_run_reports_phases_and_matches_the_cli(tmp_path, capsys):
    listener = RecordingListener()
    result = Workbench().run(request(tmp_path), listener)
    assert not result.cancelled and listener.cancelled is False
    assert [e for e in listener.events if e[0] in ("start", "end")] == [
        ("start", ("open", None)),
        ("end", "open"),
        ("start", ("preflight", None)),
        ("end", "preflight"),
        ("start", ("run", None)),
        ("end", "run"),
    ]
    assert listener.records == ROWS
    via_cli = tmp_path / "cli.jsonl"
    assert main(["run", str(tmp_path / "in.csv"), "--tests", TEST, "-o", str(via_cli)]) == 0
    assert via_cli.read_bytes() == (tmp_path / "r.jsonl").read_bytes()
    assert capsys.readouterr().out == result.text


@pytest.mark.parametrize("dedup", [True, False])
def test_cancellation_stops_the_run_and_writes_no_report(tmp_path, dedup):
    token = CancellationToken()

    class Stop(ProgressListener):
        def records_done(self, records, stats):
            token.cancel()

    report = tmp_path / "r.md"
    result = Workbench().run(
        request(
            tmp_path,
            input=csv_file(tmp_path, 1500),
            dedup=dedup,
            report=report,
            summary=tmp_path / "s.txt",
        ),
        Stop(),
        token,
    )
    assert result.cancelled
    assert not report.exists() and not (tmp_path / "s.txt").exists()
    assert result.stats.records < 1500
    assert len(result.summary.text()) >= 1 and "responses" not in result.outputs


def test_cancel_before_start_from_another_thread(tmp_path):
    token = CancellationToken()
    worker = threading.Thread(target=token.cancel)
    worker.start()
    worker.join()
    result = Workbench().run(request(tmp_path), None, token)
    assert result.cancelled


def test_filters_notes_and_errors(tmp_path):
    listener = RecordingListener()
    result = Workbench().run(
        request(tmp_path, filters=["occurrenceID=o1|o2", "dwc:nothing=x"]), listener
    )
    assert ("filtered", (0, ROWS)) in listener.events
    assert any("dwc:nothing" in w for w in listener.warnings)
    assert result.stats.records == 0
    for bad in (
        {"filters": ["nonsense"]},
        {"tests": []},
        {"tests": ["NO_SUCH_TEST"]},
        {"workers": 0},
        {"processes": 2, "workers": 2},
    ):
        with pytest.raises(WorkbenchError):
            Workbench().prepare(request(tmp_path, **bad))


def test_exclude_and_skip_unbound(tmp_path):
    both = request(tmp_path, tests=[TEST, EVENT_DATE])
    prepared = Workbench().prepare(both)
    assert [r.status for r in prepared.rows()] == ["BOUND", "UNBOUND"]
    skipped = Workbench().prepare(request(tmp_path, tests=[TEST, EVENT_DATE], skip_unbound=True))
    assert [r.label for r in skipped.rows()] == [TEST]
    excluded = Workbench().prepare(request(tmp_path, tests=[TEST, EVENT_DATE], exclude=[TEST]))
    assert [r.label for r in excluded.rows()] == [EVENT_DATE]
    assert "UNBOUND" in prepared.text()


def test_parameter_files_round_trip_and_override(tmp_path):
    path = tmp_path / "p.yaml"
    save_parameters({"bdqval:sourceAuthority": "My list"}, path)
    assert path.read_text().startswith("bdq_parameters: 1")
    assert load_parameters(path) == {"bdqval:sourceAuthority": "My list"}
    assert parameters_from_text("parameters:\n  sourceAuthority: X\n") == {
        "dwc:sourceAuthority": "X"
    }
    for bad in (
        "- a",
        "parameters: [1]",
        "bdq_parameters: 9\nparameters: {}",
        "parameters: {a: [1]}",
    ):
        with pytest.raises(WorkbenchError):
            parameters_from_text(bad)
    with pytest.raises(WorkbenchError):
        load_parameters(tmp_path / "missing.yaml")

    workbench = Workbench()
    from_file = workbench.prepare(request(tmp_path, tests=[SEX], parameters_file=path))
    assert from_file.parameters == {"bdqval:sourceAuthority": "My list"}
    overridden = workbench.prepare(
        request(tmp_path, tests=[SEX], parameters_file=path, param=["bdqval:sourceAuthority=Other"])
    )
    assert overridden.items[0].parameters == {"bdqval:sourceAuthority": "Other"}


def test_parameter_table_and_unknown_terms():
    registry = Workbench().registry
    rows = parameter_table(registry, [SEX, TEST], {"bdqval:sourceAuthority": "L"})
    assert [r.term for r in rows] == ["bdqval:sourceAuthority"]
    assert rows[0].tests == (SEX,) and rows[0].value == "L" and rows[0].defaults[SEX]
    assert unknown_parameters(
        {"bdqval:sourceAuthority": "x", "dwc:foo": "y"}, registry, [TEST]
    ) == [
        "bdqval:sourceAuthority",
        "dwc:foo",
    ]


def test_parameters_command(tmp_path, capsys):
    out = tmp_path / "p.yaml"
    assert main(["parameters", "--tests", SEX, "--param", "sourceAuthority=Z", "-o", str(out)]) == 0
    assert load_parameters(out) == {"dwc:sourceAuthority": "Z"}
    assert "warning: no selected Test declares dwc:sourceAuthority" in capsys.readouterr().err


def test_filter_builder_and_distinct_values(tmp_path):
    opened = Workbench().open(request(tmp_path))
    builder = FilterBuilder(opened.dataset.terms)
    builder.add("occurrenceID", ["o1", "o2"])
    builder.add_text("sex=male")
    builder.add("occurrenceID", ["o4"])  # replaces
    assert builder.texts() == ["sex=male", "dwc:occurrenceID=o4"] or builder.texts()[-1].endswith(
        "o4"
    )
    assert builder.count(opened.dataset).kept == 1
    builder.remove("occurrenceID")
    assert builder.count(opened.dataset).kept == ROWS
    builder.add("country", ["x"])
    assert builder.unknown_terms() == ("dwc:country",)
    with pytest.raises(WorkbenchError):
        builder.add("sex", [])
    assert distinct_values(opened.dataset, "dwc:sex") == [("male", ROWS)]
    assert distinct_values(opened.dataset, "dwc:occurrenceID", limit=2, scan=4)[0] == ("", 2)


def test_view_builder_edits_previews_and_saves(tmp_path):
    archive = zipped(event_archive(tmp_path / "e"), tmp_path / "e.zip")
    schema = read_schema(archive)
    outline = schema_outline(schema)
    assert {t.name for t in outline if t.joinable}
    builder = ViewBuilder(schema)
    assert builder.grain == "occurrence.csv" and builder.joinable() == ["event.csv"]
    assert "dwc:eventDate" not in builder.mapped_terms()
    builder.join("event.csv", JoinPolicy.FIRST)
    assert "dwc:eventDate" in builder.mapped_terms()
    rows = builder.preview(2)
    assert len(rows) == 2 and rows[0].get("dwc:eventDate")
    saved = tmp_path / "v.yaml"
    builder.save(saved)
    again = ViewBuilder.from_view(schema, load_view(saved))
    assert again.view() == builder.view()
    builder.unjoin("event.csv")
    assert "dwc:eventDate" not in builder.mapped_terms()
    builder.map_term("dwc:eventDate", "event.csv")
    assert builder.problems()  # mapped but not joined
    with pytest.raises(WorkbenchError):
        builder.dataset()
    builder.set_grain("event.csv")
    assert not builder.problems()
    builder.suggest()
    assert builder.policy_choices()


def test_run_isolated(tmp_path):
    listener = RecordingListener()
    out = Workbench().run_isolated(request(tmp_path), TEST, limit=4, listener=listener)
    assert out.records == 4 and len(out.responses) == 4
    assert out.status_counts == {"RUN_HAS_RESULT": 4}
    assert [r.result for r in out.responses] == [
        "NOT_COMPLIANT",
        "COMPLIANT",
        "COMPLIANT",
        "NOT_COMPLIANT",
    ]
    assert listener.cancelled is False
    assert not (tmp_path / "r.jsonl").exists()  # isolated runs write nothing
    with pytest.raises(WorkbenchError):
        Workbench().run_isolated(request(tmp_path), "NO_SUCH_TEST")
    with pytest.raises(WorkbenchError):
        Workbench().run_isolated(request(tmp_path), "MEASURE_VALIDATIONTESTS_COMPLIANT")


def test_run_test_command(tmp_path, capsys):
    argv = ["run-test", str(tmp_path / "in.csv"), TEST, "--limit", "2", "--show", "1"]
    csv_file(tmp_path)
    assert main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].endswith("BOUND, 2 record(s)") and lines[1].startswith("RUN_HAS_RESULT")
    assert lines[-1].startswith("record 1")
    assert main(["run-test", str(tmp_path / "in.csv"), "NOPE"]) == 2


def test_cli_parameters_file_and_exclude(tmp_path, capsys):
    path = tmp_path / "p.yaml"
    save_parameters({"bdqval:sourceAuthority": "Mine"}, path)
    out = tmp_path / "r.jsonl"
    argv = ["run", str(csv_file(tmp_path)), "--tests", f"{TEST},{SEX}", "-o", str(out)]
    assert main([*argv, "--parameters", str(path), "--exclude", TEST]) == 0
    labels = {json.loads(line)["label"] for line in out.read_text().splitlines()}
    assert labels == {SEX}
    assert main([*argv, "--parameters", str(tmp_path / "nope.yaml")]) == 2
    assert "cannot read parameter file" in capsys.readouterr().err


def test_facade_imports_no_gui_toolkit():
    import subprocess
    import sys

    code = (
        "import sys, bdq_workbench.app, bdq_workbench.cli;"
        "bad=[m for m in sys.modules if m.split('.')[0] in ('tkinter','_tkinter')];"
        "sys.exit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
