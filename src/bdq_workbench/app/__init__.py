"""The application facade: the workbench's functions as library calls, with no GUI.

The command line and the desktop GUI both use this package, so nothing the GUI does is
out of reach of a script. It imports no GUI toolkit.
"""

from .builders import (
    FilterBuilder,
    TableOutline,
    ViewBuilder,
    apply_filters,
    distinct_values,
    filter_text,
    parse_filters,
    schema_outline,
)
from .events import (
    CancellationToken,
    ProgressListener,
    RecordingListener,
    RunCancelled,
    WorkbenchError,
)
from .parameters import (
    ParameterRow,
    load_parameters,
    merge_parameters,
    parameter_table,
    parameters_from_text,
    parameters_to_yaml,
    save_parameters,
    unknown_parameters,
)
from .workbench import (
    IsolatedResult,
    PreflightRow,
    Prepared,
    RunRequest,
    RunResult,
    Workbench,
    parse_join_policies,
    plan_items,
    select_tests,
)

__all__ = [
    "CancellationToken",
    "FilterBuilder",
    "IsolatedResult",
    "ParameterRow",
    "PreflightRow",
    "Prepared",
    "ProgressListener",
    "RecordingListener",
    "RunCancelled",
    "RunRequest",
    "RunResult",
    "TableOutline",
    "ViewBuilder",
    "Workbench",
    "WorkbenchError",
    "apply_filters",
    "distinct_values",
    "filter_text",
    "load_parameters",
    "merge_parameters",
    "parameter_table",
    "parameters_from_text",
    "parameters_to_yaml",
    "parse_filters",
    "parse_join_policies",
    "plan_items",
    "save_parameters",
    "schema_outline",
    "select_tests",
    "unknown_parameters",
]
