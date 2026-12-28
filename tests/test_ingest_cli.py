import json

import pytest

from archives import event_archive, occurrence_archive, zipped
from bdq_workbench.cli import main

TEST = "VALIDATION_OCCURRENCEID_NOTEMPTY"
EVENT_DATE = "VALIDATION_EVENTDATE_NOTEMPTY"


def responses(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_inspect_and_suggest_view(tmp_path, capsys):
    archive = zipped(event_archive(tmp_path / "e"), tmp_path / "e.zip")
    assert main(["inspect", str(archive), "--counts"]) == 0
    out = capsys.readouterr().out
    assert "occurrence.csv" in out and "event.csv" in out and "-> event.csv" in out

    view_file = tmp_path / "view.yaml"
    assert main(["suggest-view", str(archive), "-o", str(view_file)]) == 0
    assert "grain: occurrence.csv" in view_file.read_text()
    assert main(["suggest-view", str(tmp_path / "missing.zip")]) == 2


def test_run_with_auto_view_joins_event_terms(tmp_path, capsys):
    archive = zipped(event_archive(tmp_path / "e"), tmp_path / "e.zip")
    out = tmp_path / "r.jsonl"
    saved = tmp_path / "saved.yaml"
    argv = ["run", str(archive), "--tests", EVENT_DATE, "-o", str(out)]
    assert main([*argv, "--auto-view", "--save-view", str(saved)]) == 0
    statuses = [r["status"] for r in responses(out)]
    assert statuses == ["RUN_HAS_RESULT"] * 4
    assert [r["result"] for r in responses(out)] == ["COMPLIANT"] * 3 + ["NOT_COMPLIANT"]
    assert saved.exists()

    # the saved view reproduces the run
    again = tmp_path / "again.jsonl"
    assert (
        main(["run", str(archive), "--tests", EVENT_DATE, "-o", str(again), "--view", str(saved)])
        == 0
    )
    assert responses(again) == responses(out)

    # without a view only the grain table is read, so the event date is not there
    core_only = tmp_path / "core.jsonl"
    assert main(["run", str(archive), "--tests", EVENT_DATE, "-o", str(core_only)]) == 0
    assert "not joined" in capsys.readouterr().err
    assert {r["result"] for r in responses(core_only)} == {"NOT_COMPLIANT"}


def test_cli_option_conflicts(tmp_path, capsys):
    archive = occurrence_archive(tmp_path / "a")
    base = ["run", str(archive), "--tests", TEST, "-o", str(tmp_path / "r.jsonl")]
    assert main([*base, "--view", "v.yaml", "--auto-view"]) == 2
    assert main([*base, "--join-policy", "multimedia.txt=bogus", "--auto-view"]) == 2
    assert main([*base, "--table", "nope"]) == 2
    assert main([*base, "--auto-view", "--join-policy", "error"]) == 2  # several media rows
    assert "multimedia.txt" in capsys.readouterr().err


def test_xlsx_shows_sources_of_joined_values(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    archive = event_archive(tmp_path / "e")
    out = tmp_path / "r.jsonl"
    xlsx = tmp_path / "r.xlsx"
    argv = ["run", str(archive), "--tests", EVENT_DATE, "-o", str(out), "--xlsx", str(xlsx)]
    assert main([*argv, "--auto-view"]) == 0
    book = openpyxl.load_workbook(xlsx)
    rows = list(book["Initial Values"].iter_rows(values_only=True))
    assert "Source" in rows[0]
    assert any("event.csv" in str(cell) for row in rows[1:] for cell in row)
    summary = [r for r in book["Summary"].iter_rows(values_only=True) if r]
    assert any(r[0] == "Dataset view" for r in summary)
