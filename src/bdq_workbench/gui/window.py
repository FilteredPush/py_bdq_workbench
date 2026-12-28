"""The tkinter widgets. All logic is in :mod:`bdq_workbench.gui.viewmodels`.

Long work (opening data, preflight, runs, value lists) runs in a :class:`Task` on a worker
thread; the widgets poll its queue from the Tk thread with ``after``, so no widget is ever
touched from another thread.
"""

import argparse
import sys
import time
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .. import __version__
from ..app import IsolatedResult, Prepared, RunResult, Workbench, WorkbenchError
from ..ingest import JoinPolicy
from .viewmodels import (
    PHASE_TITLES,
    PHASES,
    REPORT_FORMATS,
    IsolatedModel,
    ParameterModel,
    PreflightModel,
    ProgressState,
    SessionModel,
    SummaryModel,
    Task,
    join_policy_names,
)

POLL_MS = 100
NO_USE_CASE = "(none)"
PAD: dict[str, Any] = {"padx": 6, "pady": 3}


def show_error(title: str, message: str) -> None:
    messagebox.showerror(title, message)


def show_info(title: str, message: str) -> None:
    messagebox.showinfo(title, message)


def ask_yes_no(title: str, message: str) -> bool:
    return bool(messagebox.askyesno(title, message))


def tree(parent: tk.Misc, columns: Sequence[tuple[str, str, int]], height: int = 8) -> ttk.Treeview:
    """A Treeview with a vertical scrollbar; columns are (id, heading, width)."""
    frame = ttk.Frame(parent)
    view = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", height=height)
    for key, heading, width in columns:
        view.heading(key, text=heading)
        view.column(key, width=width, anchor="w")
    scroll = ttk.Scrollbar(frame, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    view.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    view.container = frame  # type: ignore[attr-defined]
    return view


def pack_tree(view: ttk.Treeview, **options: Any) -> None:
    options.setdefault("fill", "both")
    options.setdefault("expand", True)
    view.container.pack(**options)  # type: ignore[attr-defined]


def text_box(parent: tk.Misc, height: int = 8) -> tuple[tk.Text, ttk.Frame]:
    frame = ttk.Frame(parent)
    box = tk.Text(frame, height=height, wrap="word", state="disabled")
    scroll = ttk.Scrollbar(frame, orient="vertical", command=box.yview)
    box.configure(yscrollcommand=scroll.set)
    box.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    return box, frame


def selected(box: tk.Listbox) -> list[int]:
    return list(box.curselection())  # type: ignore[no-untyped-call]


def set_text(box: tk.Text, text: str) -> None:
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.insert("1.0", text)
    box.configure(state="disabled")


class WorkbenchWindow:
    """The main window: a notebook that follows the workflow from dataset to results."""

    def __init__(self, root: tk.Tk | tk.Toplevel, workbench: Workbench | None = None) -> None:
        self.root = root
        root.title(f"BDQ Workbench {__version__}")
        root.geometry("1000x720")
        self.session = SessionModel(workbench)
        self.parameters = ParameterModel(self.session.registry)
        self.preflight: PreflightModel | None = None
        self.summary: SummaryModel | None = None
        self.progress = ProgressState()
        self.task: Task[Any] | None = None
        self._after: str | None = None
        self._buttons: list[ttk.Button] = []
        self.isolated_window: tk.Toplevel | None = None
        self._auto_outdir = ""
        self.status = tk.StringVar(value="Choose a dataset.")
        self.notebook = ttk.Notebook(root)
        ttk.Label(root, textvariable=self.status, anchor="w", relief="sunken").pack(
            fill="x", side="bottom"
        )
        self.notebook.pack(fill="both", expand=True)
        self._build_dataset()
        self._build_tests()
        self._build_filters()
        self._build_view()
        self._build_parameters()
        self._build_run()
        self._build_results()
        self._load_use_cases()
        self._load_tests()
        root.protocol("WM_DELETE_WINDOW", self.close)

    # ---- plumbing --------------------------------------------------------

    def _tab(self, title: str) -> ttk.Frame:
        frame = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(frame, text=title)
        return frame

    def _button(self, parent: tk.Misc, text: str, command: Callable[[], object]) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command)
        self._buttons.append(button)
        return button

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.finished

    def _set_busy(self, busy: bool) -> None:
        for button in self._buttons:
            button.state(["disabled"] if busy else ["!disabled"])
        self.cancel_button.state(["!disabled"] if busy else ["disabled"])

    def start_task(self, task: "Task[Any]", on_done: Callable[["Task[Any]"], None]) -> None:
        """Run a task and call ``on_done(task)`` on the Tk thread when it ends."""
        if self.busy or self._after is not None:
            return
        self.task = task
        self.progress = ProgressState()
        self._set_busy(True)
        task.start()
        self._refresh_progress()
        self._poll(task, on_done)

    def _poll(self, task: "Task[Any]", on_done: Callable[["Task[Any]"], None]) -> None:
        finished = False
        for event in task.poll():
            self.progress.apply(event)
            finished = finished or event.name == "done"
        if finished:
            self._after = None
            self._set_busy(False)
            self._refresh_progress()
            on_done(task)
        else:
            self._refresh_progress()
            self._after = self.root.after(POLL_MS, self._poll, task, on_done)

    def wait_idle(self, timeout: float = 60.0) -> None:
        """Process events until the current task has ended (for tests and scripts)."""
        end = time.monotonic() + timeout
        while self.busy or self._after is not None:
            self.root.update()
            time.sleep(0.01)
            if time.monotonic() > end:
                raise TimeoutError("the task did not finish")
        self.root.update()

    def cancel(self) -> None:
        if self.task is not None and not self.task.finished:
            self.task.cancel()
            self.status.set("Cancelling after the current chunk of records...")

    def close(self) -> None:
        if self.busy and self.task is not None:
            if not ask_yes_no("BDQ Workbench", "A task is running. Cancel it and quit?"):
                return
            self.task.cancel()
        self.root.destroy()

    def _failed(self, task: "Task[Any]") -> bool:
        if task.error:
            self.status.set(task.error)
            show_error("BDQ Workbench", task.error)
            return True
        return False

    # ---- dataset ---------------------------------------------------------

    def _build_dataset(self) -> None:
        tab = self._tab("1. Dataset")
        self.input_var = tk.StringVar()
        self.outdir_var = tk.StringVar()
        self.grain_var = tk.StringVar()
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Dataset").pack(side="left", **PAD)
        ttk.Entry(row, textvariable=self.input_var).pack(side="left", fill="x", expand=True)
        self._button(row, "CSV/TSV/JSON...", self.browse_file).pack(side="left", **PAD)
        self._button(row, "Archive or folder...", self.browse_folder).pack(side="left")
        self._button(row, "Open", self.open_dataset).pack(side="left", **PAD)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Write results to").pack(side="left", **PAD)
        ttk.Entry(row, textvariable=self.outdir_var).pack(side="left", fill="x", expand=True)
        self._button(row, "Browse...", self.browse_outdir).pack(side="left", **PAD)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Table to test (grain)").pack(side="left", **PAD)
        self.grain_box = ttk.Combobox(row, textvariable=self.grain_var, state="readonly", width=30)
        self.grain_box.pack(side="left")
        self.grain_box.bind("<<ComboboxSelected>>", lambda _e: self.change_grain())
        self.tables = tree(
            tab,
            [
                ("name", "Table", 150),
                ("type", "Row type", 110),
                ("core", "Core", 50),
                ("join", "Joins to grain", 100),
                ("terms", "Terms", 560),
            ],
        )
        pack_tree(self.tables, pady=6)
        self.dataset_notes, frame = text_box(tab, height=4)
        frame.pack(fill="x")

    def browse_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose a dataset",
            filetypes=[("Data", "*.csv *.tsv *.txt *.json *.zip"), ("All files", "*")],
        )
        if path:
            self.input_var.set(path)
            self.open_dataset()

    def browse_folder(self) -> None:
        path = filedialog.askdirectory(title="Choose a Darwin Core Archive or Data Package folder")
        if path:
            self.input_var.set(path)
            self.open_dataset()

    def browse_outdir(self) -> None:
        path = filedialog.askdirectory(title="Choose where to write results")
        if path:
            self.outdir_var.set(path)

    def open_dataset(self) -> bool:
        """Read the dataset's structure (not its records). Returns whether it worked."""
        text = self.input_var.get().strip()
        if not text:
            show_error("BDQ Workbench", "Choose a dataset first.")
            return False
        chosen = self.outdir_var.get().strip()
        if chosen and chosen != self._auto_outdir:
            self.session.outdir = Path(chosen)
        else:
            self.session.outdir = None  # the dataset's own folder
        try:
            self.session.open_dataset(Path(text))
        except WorkbenchError as error:
            self.status.set(str(error))
            show_error("BDQ Workbench", str(error))
            return False
        self._auto_outdir = str(self.session.outdir) if self.session.outdir else ""
        self.outdir_var.set(self._auto_outdir)
        self.preflight = None
        self._refresh_grid()
        self._refresh_dataset()
        self._refresh_view()
        schema = self.session.schema
        if schema is None:
            self.status.set(
                f"{self.session.input.name if self.session.input else ''}: delimited file"
            )
        else:
            self.status.set(
                f"{schema.format}: {len(schema.tables)} table(s); grain {self.session.grain}"
            )
        return True

    def change_grain(self) -> None:
        try:
            self.session.set_grain(self.grain_var.get())
        except WorkbenchError as error:
            show_error("BDQ Workbench", str(error))
            return
        self._refresh_dataset()
        self._refresh_view()

    def _refresh_dataset(self) -> None:
        self.grain_box.configure(values=self.session.tables())
        self.grain_var.set(self.session.grain or "")
        self.tables.delete(*self.tables.get_children())
        for outline in self.session.outline():
            self.tables.insert(
                "",
                "end",
                values=(
                    outline.name,
                    outline.row_type,
                    "yes" if outline.declared_core else "",
                    "yes" if outline.joinable else "",
                    ", ".join(outline.terms),
                ),
            )
        set_text(self.dataset_notes, "\n".join(self.session.notes))

    # ---- tests and use cases ---------------------------------------------

    def _build_tests(self) -> None:
        tab = self._tab("2. Tests")
        self.use_case_var = tk.StringVar(value=NO_USE_CASE)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Use Case").pack(side="left", **PAD)
        self.use_case_box = ttk.Combobox(
            row, textvariable=self.use_case_var, state="readonly", width=50
        )
        self.use_case_box.pack(side="left", fill="x", expand=True)
        self.use_case_box.bind("<<ComboboxSelected>>", lambda _e: self.choose_use_case())
        self._button(row, "Use Case file...", self.pick_definitions).pack(side="left", **PAD)
        self.use_case_info = ttk.Label(tab, text="", anchor="w")
        self.use_case_info.pack(fill="x", **PAD)
        ttk.Label(
            tab,
            text="Tests to add to (or instead of) the Use Case's Policies "
            "(select several with Ctrl/Shift):",
        ).pack(anchor="w", **PAD)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Find").pack(side="left", **PAD)
        self.find_var = tk.StringVar()
        self.find_var.trace_add("write", lambda *_: self._show_tests())
        ttk.Entry(row, textvariable=self.find_var).pack(side="left", fill="x", expand=True)
        self._button(row, "Select all SingleRecord", self.select_all_single).pack(
            side="left", **PAD
        )
        self._button(row, "Clear", self.clear_tests).pack(side="left")
        frame = ttk.Frame(tab)
        frame.pack(fill="both", expand=True, pady=4)
        self.test_list = tk.Listbox(frame, selectmode="extended", exportselection=False)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.test_list.yview)
        self.test_list.configure(yscrollcommand=scroll.set)
        self.test_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.test_list.bind("<<ListboxSelect>>", lambda _e: self._read_tests())
        self.tests_chosen = ttk.Label(tab, text="No Tests chosen", anchor="w")
        self.tests_chosen.pack(fill="x")
        self._shown: list[str] = []
        self._all_tests: list[Any] = []
        self._use_cases: dict[str, Any] = {}

    def _load_use_cases(self) -> None:
        choices = self.session.use_cases()
        self._use_cases = {c.display: c for c in choices}
        self.use_case_box.configure(values=[NO_USE_CASE, *self._use_cases])

    def _load_tests(self) -> None:
        self._all_tests = self.session.tests_available()
        self._show_tests()

    def _show_tests(self) -> None:
        wanted = self.find_var.get().strip().lower()
        chosen = set(self.session.tests)
        self.test_list.delete(0, "end")
        self._shown = []
        for test in self._all_tests:
            if wanted in test.label.lower() or wanted in test.kind.lower():
                self.test_list.insert("end", f"{test.label}   [{test.kind}, {test.resource_type}]")
                self._shown.append(test.label)
                if test.label in chosen:
                    self.test_list.selection_set("end")

    def _read_tests(self) -> None:
        shown = set(self._shown)
        kept = [t for t in self.session.tests if t not in shown]
        kept += [self._shown[i] for i in selected(self.test_list)]
        self.session.tests = kept
        self._refresh_tests_summary()

    def select_all_single(self) -> None:
        self.session.tests = [t.label for t in self._all_tests if t.resource_type == "SingleRecord"]
        self._show_tests()
        self._refresh_tests_summary()

    def clear_tests(self) -> None:
        self.session.tests = []
        self._show_tests()
        self._refresh_tests_summary()

    def choose_use_case(self) -> None:
        picked = self._use_cases.get(self.use_case_var.get())
        self.session.use_case = picked.name if picked else None
        self.use_case_info.configure(text=f"Policies: {picked.policies}" if picked else "")
        self._refresh_tests_summary()

    def pick_definitions(self) -> None:
        path = filedialog.askopenfilename(
            title="Use Cases and Policies (RDF)",
            filetypes=[("RDF", "*.ttl *.rdf *.xml *.jsonld *.nt"), ("All files", "*")],
        )
        if path:
            self.set_definitions([Path(path)])

    def set_definitions(self, paths: Sequence[Path]) -> None:
        previous = self.session.definitions
        self.session.definitions = list(paths)
        try:
            self._load_use_cases()
        except WorkbenchError as error:
            self.session.definitions = previous
            show_error("BDQ Workbench", str(error))
            return
        self.use_case_var.set(NO_USE_CASE)
        self.choose_use_case()

    def _refresh_tests_summary(self) -> None:
        parts = []
        if self.session.use_case:
            parts.append(f"Use Case {self.session.use_case}")
        if self.session.tests:
            parts.append(f"{len(self.session.tests)} Test(s) chosen")
        self.tests_chosen.configure(text=", ".join(parts) or "No Tests chosen")
        self._refresh_parameters()

    # ---- filters ----------------------------------------------------------

    def _build_filters(self) -> None:
        tab = self._tab("3. Record filters")
        ttk.Label(
            tab,
            text="Keep only records whose term has one of the chosen values (exact match). "
            "Filters on different terms must all match.",
        ).pack(anchor="w", **PAD)
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Term").pack(side="left", **PAD)
        self.filter_term = tk.StringVar()
        self.filter_term_box = ttk.Combobox(row, textvariable=self.filter_term, width=40)
        self.filter_term_box.pack(side="left")
        self._button(row, "Show common values", self.load_values).pack(side="left", **PAD)
        ttk.Label(tab, text="Values (select several; or type below)").pack(anchor="w", **PAD)
        frame = ttk.Frame(tab)
        frame.pack(fill="both", expand=True)
        self.value_list = tk.Listbox(frame, selectmode="extended", exportselection=False, height=8)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.value_list.yview)
        self.value_list.configure(yscrollcommand=scroll.set)
        self.value_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        row = ttk.Frame(tab)
        row.pack(fill="x")
        ttk.Label(row, text="Other values (separate with |)").pack(side="left", **PAD)
        self.filter_typed = tk.StringVar()
        ttk.Entry(row, textvariable=self.filter_typed).pack(side="left", fill="x", expand=True)
        self._button(row, "Add filter", self.add_filter).pack(side="left", **PAD)
        self._values: list[str] = []
        ttk.Label(tab, text="Filters in force").pack(anchor="w", **PAD)
        self.filter_list = tree(tab, [("filter", "term=value|value", 900)], height=5)
        pack_tree(self.filter_list)
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=4)
        self._button(row, "Remove selected", self.remove_filter).pack(side="left", **PAD)
        self._button(row, "Clear filters", self.clear_filters).pack(side="left")
        self._button(row, "Count kept records", self.count_filters).pack(side="left", **PAD)
        self.filter_count = ttk.Label(row, text="")
        self.filter_count.pack(side="left")

    def _refresh_filters(self) -> None:
        self.filter_term_box.configure(values=list(self.session.available_terms()))
        self.filter_list.delete(*self.filter_list.get_children())
        if self.session.filter_builder:
            for text in self.session.filter_builder.texts():
                self.filter_list.insert("", "end", values=(text,))
        self.filter_count.configure(text="")

    def load_values(self) -> None:
        term = self.filter_term.get().strip()
        if not term:
            show_error("BDQ Workbench", "Choose a term first.")
            return
        if self.session.input is None:
            show_error("BDQ Workbench", "Open a dataset first.")
            return
        self.status.set(f"Reading values of {term}...")
        self.start_task(Task(lambda _l, _c: self.session.value_choices(term)), self._values_loaded)

    def _values_loaded(self, task: "Task[Any]") -> None:
        if self._failed(task):
            return
        found = task.result or []
        self.value_list.delete(0, "end")
        self._values = [value for value, _n in found]
        for value, count in found:
            self.value_list.insert("end", f"{value}   ({count})")
        self.status.set(f"{len(found)} most common values")

    def add_filter(self) -> None:
        builder = self.session.filter_builder
        if builder is None:
            show_error("BDQ Workbench", "Open a dataset first.")
            return
        chosen = [self._values[i] for i in selected(self.value_list)]
        chosen += [v for v in self.filter_typed.get().split("|") if v != ""]
        try:
            builder.add(self.filter_term.get().strip(), chosen)
        except WorkbenchError as error:
            show_error("BDQ Workbench", str(error))
            return
        self.filter_typed.set("")
        self._refresh_filters()

    def remove_filter(self) -> None:
        builder = self.session.filter_builder
        if builder is None:
            return
        for item in self.filter_list.selection():
            text = self.filter_list.item(item, "values")[0]
            builder.remove(text.split("=", 1)[0])
        self._refresh_filters()

    def clear_filters(self) -> None:
        if self.session.filter_builder:
            self.session.filter_builder.clear()
        self._refresh_filters()

    def count_filters(self) -> None:
        builder = self.session.filter_builder
        if builder is None or self.session.input is None:
            return
        request = replace(self.session.request(for_run=False), filters=())
        workbench = self.session.workbench
        self.start_task(
            Task(lambda _l, _c: builder.count(workbench.open(request).dataset)),
            self._filters_counted,
        )

    def _filters_counted(self, task: "Task[Any]") -> None:
        if self._failed(task):
            return
        found = task.result
        text = f"keeps {found.kept} of {found.total} records"
        if found.unknown_terms:
            text += f"; not in the data: {', '.join(found.unknown_terms)}"
        self.filter_count.configure(text=text)
        self.status.set(f"Filters {text}")

    # ---- dataset view -----------------------------------------------------

    def _build_view(self) -> None:
        tab = self._tab("4. Dataset view")
        ttk.Label(
            tab,
            text="For an archive or package: join related tables to the grain table so Tests "
            "see their terms. A CSV file needs no view.",
        ).pack(anchor="w", **PAD)
        self.view_use = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            tab, text="Use this view for the run", variable=self.view_use, command=self.toggle_view
        ).pack(anchor="w", **PAD)
        self.joins = tree(
            tab,
            [
                ("table", "Related table", 180),
                ("joined", "Joined", 70),
                ("policy", "When a record has several rows", 220),
                ("counts", "Related rows", 400),
            ],
            height=6,
        )
        pack_tree(self.joins, fill="x", expand=False)
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text="Policy").pack(side="left", **PAD)
        self.policy_var = tk.StringVar(value=JoinPolicy.FIRST.value)
        ttk.Combobox(
            row,
            textvariable=self.policy_var,
            values=join_policy_names(),
            state="readonly",
            width=12,
        ).pack(side="left")
        self._button(row, "Join selected", self.join_selected).pack(side="left", **PAD)
        self._button(row, "Unjoin selected", self.unjoin_selected).pack(side="left")
        self._button(row, "Suggest view", self.suggest_view).pack(side="left", **PAD)
        self._button(row, "Count related rows", self.count_related).pack(side="left")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=3)
        self._button(row, "Preview", self.preview_view).pack(side="left", **PAD)
        self._button(row, "Save view...", self.save_view).pack(side="left")
        self._button(row, "Load view...", self.load_view).pack(side="left", **PAD)
        self.view_problems = ttk.Label(row, text="", foreground="firebrick")
        self.view_problems.pack(side="left")
        self.preview_holder = ttk.Frame(tab)
        self.preview_holder.pack(fill="both", expand=True)
        self.preview = tree(self.preview_holder, [("c", "Preview", 200)], height=8)
        pack_tree(self.preview)
        self._related: dict[str, str] = {}

    def _refresh_view(self) -> None:
        builder = self.session.view_builder
        self.joins.delete(*self.joins.get_children())
        self.view_use.set(self.session.use_view)
        self._refresh_filters()
        if builder is None:
            self.view_problems.configure(
                text="" if self.session.input is None else self.session.no_tables_message()
            )
            return
        chosen = builder.policy_choices()
        for name in builder.joinable():
            policy = chosen.get(name)
            self.joins.insert(
                "",
                "end",
                iid=name,
                values=(
                    name,
                    "yes" if policy else "",
                    policy.value if policy else "",
                    self._related.get(name, ""),
                ),
            )
        problems = builder.problems() if self.session.use_view else []
        self.view_problems.configure(text="; ".join(problems))

    def join_selected(self) -> None:
        builder = self.session.view_builder
        if builder is None:
            return
        try:
            for name in self.joins.selection():
                builder.join(name, JoinPolicy(self.policy_var.get()))
        except WorkbenchError as error:
            show_error("BDQ Workbench", str(error))
        self.session.use_view = True
        self._refresh_view()

    def unjoin_selected(self) -> None:
        if self.session.view_builder is None:
            return
        for name in self.joins.selection():
            self.session.view_builder.unjoin(name)
        self._refresh_view()

    def toggle_view(self) -> None:
        self.session.use_view = bool(self.view_use.get())
        self._refresh_view()

    def suggest_view(self) -> None:
        builder = self.session.view_builder
        if builder is None:
            return
        policy = JoinPolicy(self.policy_var.get())
        self.status.set("Suggesting a view (reads the related tables)...")
        self.start_task(
            Task(lambda _l, _c: builder.suggest(multi_policy=policy)), self._view_suggested
        )

    def _view_suggested(self, task: "Task[Any]") -> None:
        if self._failed(task):
            return
        self.session.use_view = True
        self._refresh_view()
        self.status.set("View suggested; check it and use Preview")

    def count_related(self) -> None:
        builder = self.session.view_builder
        if builder is None:
            return
        self.start_task(Task(lambda _l, _c: builder.stats()), self._related_counted)

    def _related_counted(self, task: "Task[Any]") -> None:
        if self._failed(task):
            return
        for name, found in (task.result or {}).items():
            self._related[name] = (
                f"{found.without} of {found.grain_rows} without; "
                f"{found.with_many} with several (at most {found.most})"
            )
        self._refresh_view()

    def preview_view(self) -> None:
        builder = self.session.view_builder
        if builder is None:
            return
        self.session.use_view = True
        self._refresh_view()
        self.start_task(Task(lambda _l, _c: builder.preview(20)), self._previewed)

    def _previewed(self, task: "Task[Any]") -> None:
        if self._failed(task):
            return
        records = task.result or []
        builder = self.session.view_builder
        terms = list(builder.mapped_terms())[:12] if builder else []
        self.preview.container.destroy()  # type: ignore[attr-defined]
        columns = [(f"c{i}", t.rsplit("/", 1)[-1], 110) for i, t in enumerate(terms)]
        self.preview = tree(self.preview_holder, columns, height=8)
        pack_tree(self.preview)
        for record in records:
            self.preview.insert("", "end", values=[record.get(t) or "" for t in terms])
        self.status.set(f"Previewed {len(records)} flattened records")

    def save_view(self) -> None:
        builder = self.session.view_builder
        if builder is None:
            return
        path = filedialog.asksaveasfilename(defaultextension=".yaml", title="Save the view")
        if path:
            try:
                builder.save(Path(path))
            except (WorkbenchError, OSError) as error:
                show_error("BDQ Workbench", str(error))

    def load_view(self) -> None:
        path = filedialog.askopenfilename(title="Load a view (YAML)")
        if not path:
            return
        try:
            self.session.load_view_file(Path(path))
        except WorkbenchError as error:
            show_error("BDQ Workbench", str(error))
            return
        self.session.use_view = True
        self._refresh_view()

    # ---- parameters -------------------------------------------------------

    def _build_parameters(self) -> None:
        tab = self._tab("5. Parameters")
        ttk.Label(
            tab,
            text="Parameters of the chosen Tests. Leave the value empty to use each Test's "
            "default.",
        ).pack(anchor="w", **PAD)
        self.param_grid = tree(
            tab,
            [
                ("term", "Parameter", 260),
                ("tests", "Tests", 260),
                ("default", "Default", 220),
                ("value", "Your value", 220),
            ],
            height=12,
        )
        pack_tree(self.param_grid)
        self.param_grid.bind("<<TreeviewSelect>>", lambda _e: self._param_selected())
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text="Value").pack(side="left", **PAD)
        self.param_value = tk.StringVar()
        ttk.Entry(row, textvariable=self.param_value).pack(side="left", fill="x", expand=True)
        self._button(row, "Set", self.set_parameter).pack(side="left", **PAD)
        self._button(row, "Use default", self.reset_parameter).pack(side="left")
        row = ttk.Frame(tab)
        row.pack(fill="x")
        self._button(row, "Load parameters...", self.load_parameters).pack(side="left", **PAD)
        self._button(row, "Save parameters...", self.save_parameters).pack(side="left")
        self.param_note = ttk.Label(row, text="")
        self.param_note.pack(side="left", **PAD)
        self._refresh_parameters()

    def _chosen_labels(self) -> list[str] | None:
        """The Tests the Parameters page lists; every Test when a Use Case or none is chosen."""
        if self.session.tests and not self.session.use_case:
            return list(self.session.tests)
        return None

    def _refresh_parameters(self) -> None:
        keep = list(self.param_grid.selection())
        self.param_grid.delete(*self.param_grid.get_children())
        for row in self.parameters.rows(self._chosen_labels()):
            defaults = sorted({d for d in row.defaults.values() if d})
            self.param_grid.insert(
                "",
                "end",
                iid=row.term,
                values=(row.term, ", ".join(row.tests), ", ".join(defaults), row.value or ""),
            )
        now = set(self.param_grid.get_children())
        self.param_grid.selection_set([i for i in keep if i in now])
        unknown = self.parameters.unknown(self._chosen_labels())
        self.param_note.configure(
            text=f"not declared by any chosen Test: {', '.join(unknown)}" if unknown else ""
        )

    def _param_selected(self) -> None:
        picked = self.param_grid.selection()
        if picked:
            self.param_value.set(self.parameters.values.get(picked[0], ""))

    def set_parameter(self) -> None:
        picked = self.param_grid.selection()
        if picked:
            self.parameters.set_value(picked[0], self.param_value.get())
            self._refresh_parameters()

    def reset_parameter(self) -> None:
        picked = self.param_grid.selection()
        if picked:
            self.parameters.set_value(picked[0], None)
            self.param_value.set("")
            self._refresh_parameters()

    def load_parameters(self) -> None:
        path = filedialog.askopenfilename(title="Load parameters (YAML)")
        if path:
            self.read_parameter_file(Path(path))

    def read_parameter_file(self, path: Path) -> None:
        try:
            self.parameters.load(path)
        except WorkbenchError as error:
            show_error("BDQ Workbench", str(error))
            return
        self._refresh_parameters()

    def save_parameters(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".yaml", title="Save parameters")
        if path:
            try:
                self.parameters.save(Path(path))
            except WorkbenchError as error:
                show_error("BDQ Workbench", str(error))

    # ---- preflight and run -------------------------------------------------

    def _build_run(self) -> None:
        tab = self._tab("6. Preflight and run")
        options = ttk.LabelFrame(tab, text="Run options", padding=4)
        options.pack(fill="x")
        self.format_var = tk.StringVar(value="html")
        ttk.Label(options, text="Report").pack(side="left", **PAD)
        ttk.Combobox(
            options,
            textvariable=self.format_var,
            values=list(REPORT_FORMATS),
            state="readonly",
            width=9,
        ).pack(side="left")
        self.xlsx_var = tk.BooleanVar(value=False)
        self.amended_var = tk.BooleanVar(value=False)
        self.dedup_var = tk.BooleanVar(value=True)
        self.leave_out_var = tk.BooleanVar(value=True)
        self.workers_var = tk.IntVar(value=1)
        for text, var in (
            ("XLSX workbook", self.xlsx_var),
            ("Amended CSV", self.amended_var),
            ("Reduce repeated calls", self.dedup_var),
            ("Leave out Tests with no data", self.leave_out_var),
        ):
            ttk.Checkbutton(options, text=text, variable=var).pack(side="left", **PAD)
        ttk.Label(options, text="Workers").pack(side="left")
        ttk.Spinbox(options, from_=1, to=64, width=4, textvariable=self.workers_var).pack(
            side="left"
        )
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=4)
        self._button(row, "Preflight", self.start_preflight).pack(side="left", **PAD)
        self._button(row, "Start run", self.start_run).pack(side="left")
        self.cancel_button = ttk.Button(row, text="Cancel", command=self.cancel)
        self.cancel_button.pack(side="left", **PAD)
        self.cancel_button.state(["disabled"])
        self._button(row, "Run selected Test alone", self.run_selected_alone).pack(side="left")
        ttk.Label(row, text="first").pack(side="left", **PAD)
        self.limit_var = tk.IntVar(value=100)
        ttk.Spinbox(row, from_=1, to=1000000, width=7, textvariable=self.limit_var).pack(
            side="left"
        )
        ttk.Label(row, text="records").pack(side="left", **PAD)
        self.preflight_line = ttk.Label(tab, text="Run the preflight to see how each Test binds.")
        self.preflight_line.pack(anchor="w")
        self.grid = tree(
            tab,
            [
                ("run", "Run", 50),
                ("label", "Test", 330),
                ("kind", "Kind", 90),
                ("status", "Binding", 110),
                ("notes", "Notes", 400),
            ],
            height=9,
        )
        pack_tree(self.grid)
        self.grid.bind("<Double-1>", lambda _e: self.toggle_selected())
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=2)
        self._button(row, "Include/leave out selected", self.toggle_selected).pack(
            side="left", **PAD
        )
        ttk.Label(row, text="(or double-click a Test)").pack(side="left")
        stages = ttk.Frame(tab)
        stages.pack(fill="x")
        self.stage_labels: dict[str, ttk.Label] = {}
        for phase in PHASES:
            label = ttk.Label(stages, text=PHASE_TITLES[phase], width=22)
            label.pack(side="left", **PAD)
            self.stage_labels[phase] = label
        self.bar = ttk.Progressbar(tab, mode="determinate", maximum=100)
        self.bar.pack(fill="x", **PAD)
        self.counters = ttk.Label(tab, text="")
        self.counters.pack(anchor="w")
        self.log, frame = text_box(tab, height=5)
        frame.pack(fill="both", expand=True)

    def _refresh_progress(self) -> None:
        marks = {"waiting": "", "running": " ...", "done": " \u2713"}
        for phase, label in self.stage_labels.items():
            label.configure(text=PHASE_TITLES[phase] + marks[self.progress.status[phase]])
        fraction = self.progress.fraction()
        if fraction is None:
            self.bar.configure(mode="determinate", value=0)
        else:
            self.bar.configure(mode="determinate", value=fraction * 100)
        self.counters.configure(text=self.progress.line())
        set_text(self.log, "\n".join(self.progress.log[-200:]))

    def _apply_options(self) -> None:
        self.session.report_format = self.format_var.get()
        self.session.write_xlsx = bool(self.xlsx_var.get())
        self.session.write_amended = bool(self.amended_var.get())
        self.session.dedup = bool(self.dedup_var.get())
        self.session.skip_unbound = bool(self.leave_out_var.get())
        try:
            self.session.workers = int(self.workers_var.get())
        except tk.TclError:
            self.session.workers = 0
        if self.outdir_var.get().strip():
            self.session.outdir = Path(self.outdir_var.get().strip())
        self.session.parameters = dict(self.parameters.values)

    def _ready(self) -> bool:
        self._apply_options()
        problems = self.session.problems()
        if problems:
            show_error("BDQ Workbench", "Cannot start yet:\n- " + "\n- ".join(problems))
        return not problems

    def start_preflight(self) -> None:
        if not self._ready():
            return
        try:
            request = self.session.request(for_run=False)
        except (WorkbenchError, OSError) as error:
            show_error("BDQ Workbench", str(error))
            return
        workbench = self.session.workbench
        self.status.set("Preflight: reading the data and binding the Tests...")
        self.start_task(
            Task(lambda listener, cancel: workbench.preflight(request, listener, cancel)),
            self._preflight_done,
        )

    def _preflight_done(self, task: "Task[Any]") -> None:
        if task.cancelled:
            self.status.set("Preflight cancelled.")
            return
        if self._failed(task):
            return
        prepared: Prepared = task.result
        self.preflight = PreflightModel(prepared)
        self._refresh_grid()
        self.progress.log.extend(f"note: {n}" for n in self.preflight.notes())
        self._refresh_progress()
        self.status.set(self.preflight.headline())

    def _refresh_grid(self) -> None:
        model = self.preflight
        self.grid.delete(*self.grid.get_children())
        if model is None:
            self.preflight_line.configure(text="Run the preflight to see how each Test binds.")
            return
        for row in model.rows:
            self.grid.insert(
                "",
                "end",
                iid=row.label,
                values=(
                    "yes" if model.included(row) and row.runnable else "no",
                    row.label,
                    row.kind,
                    row.status,
                    "; ".join(row.notes),
                ),
            )
        self.preflight_line.configure(text=model.headline())

    def toggle_selected(self) -> None:
        if self.preflight is None:
            return
        for label in self.grid.selection():
            self.preflight.toggle(label)
        self._refresh_grid()

    def start_run(self) -> None:
        if not self._ready():
            return
        model = self.preflight
        if model is not None and not model.can_start():
            show_error("BDQ Workbench", "No runnable Tests are included.")
            return
        if (
            model is not None
            and model.unresolved()
            and not self.session.skip_unbound
            and not ask_yes_no(
                "BDQ Workbench",
                f"{len(model.unresolved())} Test(s) cannot run on this data and will be "
                "reported as UNABLE_TO_RUN or run with absent input. Continue?",
            )
        ):
            return
        try:
            request = self.session.request()
        except (WorkbenchError, OSError) as error:
            show_error("BDQ Workbench", str(error))
            return
        prepared = None
        if model is not None:
            request = model.request(request, leave_out_unresolved=self.session.skip_unbound)
            if model.reusable(request):
                prepared = replace(model.prepared, request=request)
        workbench = self.session.workbench
        self.summary = None
        self.status.set("Running...")
        self.start_task(
            Task(lambda listener, cancel: workbench.run(request, listener, cancel, None, prepared)),
            self._run_done,
        )

    def _run_done(self, task: "Task[Any]") -> None:
        if task.cancelled:
            self.status.set("Run cancelled.")
            return
        if self._failed(task):
            return
        result: RunResult = task.result
        self.summary = SummaryModel(result)
        self._refresh_results()
        self.notebook.select(self.results_tab)  # type: ignore[no-untyped-call]
        self.status.set("Run cancelled." if result.cancelled else "Run finished.")

    def run_selected_alone(self) -> None:
        picked = self.grid.selection()
        if self.preflight is None or not picked:
            show_error("BDQ Workbench", "Run the preflight and select a Test in the grid first.")
            return
        if not self._ready():
            return
        label = picked[0]
        request = self.session.request(for_run=False)
        limit = int(self.limit_var.get())
        workbench = self.session.workbench
        self.start_task(
            Task(
                lambda listener, cancel: workbench.run_isolated(
                    request, label, limit=limit, listener=listener, cancel=cancel
                )
            ),
            self._isolated_done,
        )

    def _isolated_done(self, task: "Task[Any]") -> None:
        if task.cancelled or self._failed(task):
            return
        result: IsolatedResult = task.result
        model = IsolatedModel(result)
        window = tk.Toplevel(self.root)
        window.title(f"{result.binding.label} on its own")
        ttk.Label(window, text=model.headline()).pack(anchor="w", **PAD)
        grid = tree(
            window,
            [
                ("record", "Record", 70),
                ("status", "Status", 130),
                ("result", "Result", 220),
                ("comment", "Comment", 520),
            ],
            height=18,
        )
        pack_tree(grid)
        for row in model.rows():
            grid.insert("", "end", values=row)
        self.isolated_window = window
        self.status.set(model.headline())

    # ---- results ----------------------------------------------------------

    def _build_results(self) -> None:
        tab = self._tab("7. Results")
        self.results_tab = tab
        row = ttk.Frame(tab)
        row.pack(fill="x")
        self.open_report_button = ttk.Button(row, text="Open report", command=self.open_report)
        self.open_report_button.pack(side="left", **PAD)
        self.open_folder_button = ttk.Button(
            row, text="Open output folder", command=self.open_folder
        )
        self.open_folder_button.pack(side="left")
        self.summary_box, frame = text_box(tab, height=14)
        frame.pack(fill="both", expand=True, pady=4)
        ttk.Label(tab, text="Files written (double-click to open)").pack(anchor="w")
        self.files = tree(tab, [("what", "What", 260), ("path", "Path", 640)], height=6)
        pack_tree(self.files)
        self.files.bind("<Double-1>", lambda _e: self.open_selected_file())
        self._file_paths: dict[str, Path] = {}
        self._refresh_results()

    def _refresh_results(self) -> None:
        model = self.summary
        self.files.delete(*self.files.get_children())
        self._file_paths = {}
        if model is None:
            set_text(self.summary_box, "No run yet.")
            self.open_report_button.state(["disabled"])
            self.open_folder_button.state(["disabled"])
            return
        set_text(self.summary_box, model.text())
        for index, (title, path) in enumerate(model.outputs()):
            self._file_paths[str(index)] = path
            self.files.insert("", "end", iid=str(index), values=(title, str(path)))
        self.open_report_button.state(["!disabled"] if model.report_path() else ["disabled"])
        self.open_folder_button.state(["!disabled"] if self._file_paths else ["disabled"])

    def open_report(self) -> None:
        if self.summary and not self.summary.open_report():
            show_info("BDQ Workbench", "No report was written or it could not be opened.")

    def open_folder(self) -> None:
        if self.summary and self._file_paths:
            self.summary.open(next(iter(self._file_paths.values())).parent)

    def open_selected_file(self) -> None:
        picked = self.files.selection()
        if picked and self.summary:
            self.summary.open(self._file_paths[picked[0]])


def launch(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bdq-workbench-gui", description="The BDQ Workbench desktop GUI."
    )
    parser.add_argument("dataset", nargs="?", help="a dataset to open at start")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    try:
        root = tk.Tk()
    except tk.TclError as error:
        print(
            f"bdq-workbench-gui: cannot open a window ({error}). Is there a display? "
            "On a server, use 'bdq-workbench run' instead.",
            file=sys.stderr,
        )
        return 2
    window = WorkbenchWindow(root)
    if args.dataset:
        window.input_var.set(args.dataset)
        window.open_dataset()
    root.mainloop()
    return 0
