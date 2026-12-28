"""The workbench uses py_bdq_qc through its public API only (plan section 3.1)."""

import ast
from pathlib import Path

PUBLIC = {"bdq_qc", "bdq_qc.ffdq", "bdq_qc.providers", "bdq_qc.baseline"}
SOURCE = Path(__file__).resolve().parents[1] / "src" / "bdq_workbench"


def test_only_public_bdq_qc_modules_are_imported():
    offenders = []
    for path in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            offenders += [
                f"{path.name}: {name}"
                for name in names
                if (name == "bdq_qc" or name.startswith("bdq_qc.")) and name not in PUBLIC
            ]
    assert not offenders
