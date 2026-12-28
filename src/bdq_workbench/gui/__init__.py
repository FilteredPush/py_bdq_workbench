"""The desktop GUI (tkinter, optional). Importing this package never imports tkinter."""

import sys
from collections.abc import Sequence

MISSING_TKINTER = (
    "bdq-workbench-gui needs tkinter, which this Python does not have. Install it with your "
    "system's package manager (for example 'sudo apt install python3-tk' on Debian or Ubuntu); "
    "the command line, 'bdq-workbench run', works without it."
)


def tkinter_available() -> bool:
    try:
        import tkinter  # noqa: F401
    except ImportError:
        return False
    return True


def main(argv: Sequence[str] | None = None) -> int:
    """Start the GUI. Returns 2, with a message on standard error, if it cannot start."""
    if not tkinter_available():
        print(f"bdq-workbench-gui: {MISSING_TKINTER}", file=sys.stderr)
        return 2
    from .window import launch

    return launch(argv)
