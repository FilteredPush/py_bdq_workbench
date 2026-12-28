"""GUI view-models: no tkinter, no display."""

import sys
import threading
import time
from pathlib import Path

import pytest

from archives import event_archive, zipped
from bdq_workbench.app import (
    CancellationToken,
    RunResult,
    Workbench,
    WorkbenchError,
)
from bdq_workbench.gui import MISSING_TKINTER, main
from bdq_workbench.gui.viewmodels import (
    IsolatedModel,
    ParameterModel,
    PreflightModel,
    ProgressState,
    SessionModel,
    SummaryModel,
    Task,
    TaskEvent,
)

TEST = "VALIDATION_OCCURRENCEID_NOTEMPTY"
SEX = "VALIDATION_SEX_STANDARD"
UNBOUND = "VALIDATION_EVENTDATE_NOTEMPTY"


def csv_file(tmp_path: Path, rows: int = 7) -> Path:
    path = tmp_path / "in.csv"
    lines = ["occurrenceID,sex"] + [
        f"{'' if i % 3 == 0 else 'o' + str(i)},{'male' if i % 2 else 'female'}" for i in range(rows)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def finished(task: Task) -> list[TaskEvent]:
    """Poll a task until it reports ``done``; returns every event."""
    found: list[TaskEvent] = []
    end = time.monotonic() + 60
    while time.monotonic() < end:
        found += task.poll()
        if found and found[-1].name == "done":
            return found
        time.sleep(0.01)
    raise TimeoutError


@pytest.fixture(scope="module")
def workbench() -> Workbench:
    return Workbench()


def test_session_builds_the_request_the_cli_would(tmp_path, workbench):
    session = SessionModel(workbench)
    outline = session.open_dataset(csv_file(tmp_path))
    assert len(outline) == 1 and outline[0].row_type == "delimited"
    assert session.outdir == tmp_path
    assert "choose a Use Case or some Tests" in session.problems()
    session.tests = [TEST]
    session.parameters = {"bdq:sourceAuthority": "X"}
    assert session.filter_builder is not None
    session.filter_builder.add("sex", ["male"])
    request = session.request()
    assert request.tests == [TEST]
    assert request.filters == ["dwc:sex=male"]
    assert request.param == ["bdq:sourceAuthority=X"]
    assert request.output == tmp_path / "in-bdq-responses.jsonl"
    assert request.report == tmp_path / "in-bdq-report.html"
    assert request.view is None and request.table is None
    assert session.request(for_run=False).report is None
    assert request.skip_unbound and not session.request(for_run=False).skip_unbound
    assert session.problems() == []
    session.report_format = "text"
    assert session.output_paths()["report"].suffix == ".txt"


def test_session_refuses_a_request_without_a_dataset(workbench):
    with pytest.raises(WorkbenchError):
        SessionModel(workbench).request()
    with pytest.raises(WorkbenchError):
        SessionModel(workbench).open_dataset(Path("/nonexistent/data.csv"))


def test_use_cases_and_tests_are_listed(workbench):
    session = SessionModel(workbench)
    choices = session.use_cases()
    assert choices and all(c.name and c.policies for c in choices)
    assert any(
        t.label == TEST and t.resource_type == "SingleRecord" for t in session.tests_available()
    )


def test_value_choices_offer_common_values(tmp_path, workbench):
    session = SessionModel(workbench)
    session.open_dataset(csv_file(tmp_path))
    found = session.value_choices("sex")
    assert dict(found) == {"male": 3, "female": 4}
    assert found[0][0] == "female"


def test_view_in_use_is_saved_and_requested(tmp_path, workbench):
    session = SessionModel(workbench)
    archive = zipped(event_archive(tmp_path / "e"), tmp_path / "e.zip")
    outline = session.open_dataset(archive)
    assert len(outline) > 1 and any(t.joinable for t in outline)
    assert session.view_builder is not None
    other = next(t.name for t in outline if t.joinable)
    session.view_builder.join(other)
    session.use_view = True
    session.tests = [TEST]
    request = session.request()
    assert request.view is not None and request.view.exists()
    assert request.table is None
    assert other in session.view_builder.joinable()
    assert set(session.available_terms()) >= set(session.view_builder.mapped_terms())


def test_preflight_model_counts_and_excludes(tmp_path, workbench):
    session = SessionModel(workbench)
    session.open_dataset(csv_file(tmp_path))
    session.tests = [TEST, SEX, UNBOUND]
    request = session.request(for_run=False)
    model = PreflightModel(workbench.preflight(request))
    assert model.counts() == {"BOUND": 2, "UNBOUND": 1}
    assert [r.label for r in model.unresolved()] == [UNBOUND]
    assert model.can_start() and "3 Tests" in model.headline()
    assert model.reusable(request)
    assert model.toggle(SEX) is False and SEX in model.excluded
    assert [r.label for r in model.runnable()] == [TEST, UNBOUND]
    chosen = model.request(request, leave_out_unresolved=True)
    assert chosen.exclude == [SEX] and chosen.skip_unbound and not model.reusable(chosen)
    with pytest.raises(KeyError):
        model.toggle("NOPE")
    for label in model.labels():
        if label in model.excluded:
            continue
        model.toggle(label)
    assert not model.can_start()


def test_parameter_model_edits_saves_and_loads(tmp_path, workbench):
    model = ParameterModel(workbench.registry)
    rows = model.rows([SEX])
    assert rows
    term = rows[0].term
    model.set_value(term, " Authority ")
    assert model.values == {term: "Authority"}
    assert model.rows([SEX])[0].value == "Authority"
    assert model.unknown([TEST]) == [term]  # TEST declares no such Parameter
    path = tmp_path / "p.yaml"
    model.save(path)
    other = ParameterModel(workbench.registry)
    assert other.load(path) == []
    assert other.values == {term: "Authority"}
    model.set_value(term, "")
    assert model.values == {}
    (tmp_path / "bad.yaml").write_text("not: [valid", encoding="utf-8")
    with pytest.raises(WorkbenchError):
        other.load(tmp_path / "bad.yaml")


def test_task_runs_off_thread_and_reports_through_the_queue(tmp_path, workbench):
    session = SessionModel(workbench)
    session.open_dataset(csv_file(tmp_path))
    session.tests = [TEST]
    request = session.request()
    main_thread = threading.get_ident()
    seen: list[int] = []

    def work(listener, cancel):
        seen.append(threading.get_ident())
        return workbench.run(request, listener, cancel)

    task = Task(work).start()
    events = finished(task)
    assert seen and seen[0] != main_thread
    assert task.error is None and isinstance(task.result, RunResult)
    state = ProgressState()
    for event in events:
        state.apply(event)
    assert state.done and not state.cancelled
    assert state.status == {p: ("done" if p != "filter" else "waiting") for p in state.status} or (
        state.status["run"] == "done"
    )
    assert state.records == 7
    assert state.fraction() is None  # no filters, so the total is unknown
    summary = SummaryModel(task.result, opener=lambda path: True)
    assert summary.report_path() == request.report
    titles = [t for t, _p in summary.outputs()]
    assert titles[0] == "Human-readable report" and "Run summary" in titles
    assert summary.open_report()
    assert "Records: 7" in summary.text()


def test_task_can_be_cancelled_from_the_ui_thread():
    started = threading.Event()

    def work(listener, cancel: CancellationToken):
        listener.phase_started("run", 100)
        started.set()
        while True:
            cancel.check()
            time.sleep(0.005)

    task = Task(work).start()
    assert started.wait(10)
    task.cancel()
    events = finished(task)
    assert task.cancelled and task.error is None
    state = ProgressState()
    for event in events:
        state.apply(event)
    assert state.status["run"] == "running" and state.done


def test_task_failures_become_messages_not_crashes():
    def boom(_listener, _cancel):
        raise WorkbenchError("no such Test")

    task = Task(boom).start()
    finished(task)
    assert task.error == "no such Test"

    def crash(_listener, _cancel):
        raise RuntimeError("oops")

    task = Task(crash).start()
    finished(task)
    assert task.error == "RuntimeError: oops" and "Traceback" in task.detail


def test_progress_state_fraction_uses_filter_counts():
    state = ProgressState()
    state.apply(TaskEvent("filtered", (4, 10)))
    state.apply(TaskEvent("records_done", (2, 6, 1)))
    assert state.fraction() == 0.5 and "2 records" in state.line()
    state.apply(TaskEvent("warning", ("careful",)))
    assert state.warnings == ["careful"]


def test_isolated_model_lists_responses(tmp_path, workbench):
    session = SessionModel(workbench)
    session.open_dataset(csv_file(tmp_path))
    result = workbench.run_isolated(session.request(for_run=False), TEST, limit=3)
    model = IsolatedModel(result)
    assert len(model.rows()) == 3 and model.rows()[0][1] in (
        "RUN_HAS_RESULT",
        "INTERNAL_PREREQUISITES_NOT_MET",
    )
    assert TEST in model.headline() and "3 records" in model.headline()


def test_gui_command_reports_missing_tkinter(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tkinter", None)  # makes ``import tkinter`` fail
    assert main([]) == 2
    assert MISSING_TKINTER in capsys.readouterr().err


def test_viewmodels_and_package_import_without_tkinter():
    import subprocess

    code = (
        "import sys; sys.modules['tkinter'] = None; "
        "import bdq_workbench.gui, bdq_workbench.gui.viewmodels, bdq_workbench.cli"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
