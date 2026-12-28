"""Display smoke test: the real window, driven in code. Skipped without tkinter or a display."""

from pathlib import Path

import pytest

from archives import event_archive, zipped

tk = pytest.importorskip("tkinter")

TEST = "VALIDATION_OCCURRENCEID_NOTEMPTY"
UNBOUND = "VALIDATION_EVENTDATE_NOTEMPTY"


@pytest.fixture
def window(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"no display: {error}")
    from bdq_workbench.gui import window as widgets

    def fail(title, message):
        raise AssertionError(f"dialog: {message}")

    monkeypatch.setattr(widgets, "show_error", fail)
    monkeypatch.setattr(widgets, "ask_yes_no", lambda title, message: True)
    shown = widgets.WorkbenchWindow(root)
    yield shown
    if shown.busy and shown.task is not None:
        shown.task.cancel()
    root.destroy()


def csv_file(tmp_path: Path) -> Path:
    path = tmp_path / "in.csv"
    rows = [
        f"{'' if i % 3 == 0 else 'o' + str(i)},{'male' if i % 2 else 'female'}" for i in range(9)
    ]
    path.write_text("\n".join(["occurrenceID,sex", *rows]) + "\n", encoding="utf-8")
    return path


def test_the_whole_workflow_runs_in_a_window(window, tmp_path):
    window.input_var.set(str(csv_file(tmp_path)))
    assert window.open_dataset()
    assert len(window.tables.get_children()) == 1

    window.session.tests = [TEST, UNBOUND]
    window._show_tests()
    window.filter_term.set("sex")
    window.load_values()
    window.wait_idle()
    assert window.value_list.size() == 2
    window.value_list.selection_set(0)
    window.add_filter()
    assert len(window.filter_list.get_children()) == 1
    window.count_filters()
    window.wait_idle()
    assert "keeps" in window.filter_count.cget("text")

    window.start_preflight()
    window.wait_idle()
    assert window.preflight is not None
    rows = {
        window.grid.set(i, "label"): window.grid.set(i, "status")
        for i in window.grid.get_children()
    }
    assert rows[TEST] == "BOUND" and rows[UNBOUND] == "UNBOUND"

    window.xlsx_var.set(False)
    window.start_run()
    window.wait_idle()
    assert window.summary is not None and not window.summary.cancelled
    assert "Records:" in window.summary_box.get("1.0", "end")
    names = [window.files.set(i, "path") for i in window.files.get_children()]
    assert any(name.endswith("-bdq-report.html") for name in names)
    assert all(Path(name).exists() for name in names)
    assert window.stage_labels["run"].cget("text").endswith("\u2713")

    opened: list[Path] = []
    window.summary._open = lambda path: opened.append(path) or True
    window.open_report()
    assert opened and opened[0].suffix == ".html"


def test_run_alone_parameters_and_archive_view(window, tmp_path):
    archive = zipped(event_archive(tmp_path / "e"), tmp_path / "e.zip")
    window.input_var.set(str(archive))
    assert window.open_dataset()
    assert len(window.tables.get_children()) > 1
    joinable = list(window.joins.get_children())
    assert joinable
    window.joins.selection_set(joinable[0])
    window.join_selected()
    assert window.session.use_view
    window.preview_view()
    window.wait_idle()
    assert len(window.preview.get_children()) > 0

    window.session.tests = [TEST, "VALIDATION_SEX_STANDARD"]
    window._refresh_tests_summary()
    window.start_preflight()
    window.wait_idle()
    window.grid.selection_set(TEST)
    window.run_selected_alone()
    window.wait_idle()
    assert window.isolated_window is not None
    window.isolated_window.destroy()

    rows = window.param_grid.get_children()
    assert rows
    window.param_grid.selection_set(rows[0])
    window.param_value.set("X")
    window.set_parameter()
    assert window.parameters.values
    window.reset_parameter()
    assert not window.parameters.values


def test_cancel_button_stops_a_run(window, tmp_path):
    from bdq_workbench.gui.viewmodels import Task

    started = []

    def work(listener, cancel):
        listener.phase_started("run", 10)
        started.append(1)
        while True:
            cancel.check()

    done: list[object] = []
    window.start_task(Task(work), lambda task: done.append(task.cancelled))
    for _ in range(200):
        window.root.update()
        if started:
            break
    assert str(window.cancel_button.cget("state")) != "disabled" or window.cancel_button.instate(
        ["!disabled"]
    )
    window.cancel()
    window.wait_idle()
    assert done == [True]
    assert window.cancel_button.instate(["disabled"])
