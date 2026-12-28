"""The provenance every report carries: versions, inputs, settings and date."""

from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path

from bdq_qc.baseline import BDQ_BASELINE

from .. import __version__
from ..ingest import path_sha256

DATE = "Generated"
INPUT_NAME = "Input file"
INPUT_HASH = "Input SHA-256"


def file_sha256(path: Path) -> str:
    """SHA-256 of a file; of a directory, over its file names and contents in name order."""
    return path_sha256(path)


def library_version() -> str:
    try:
        return metadata.version("py-bdq-qc")
    except metadata.PackageNotFoundError:
        return "unknown"


def build_provenance(
    date: str,
    input_path: Path,
    *,
    replay: Sequence[str] = (),
    live: Sequence[str] = (),
    measure_phase: str | None = None,
    settings: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Ordered provenance items; the same inputs and date give the same items."""
    items = {
        DATE: date,
        "py_bdq_workbench": __version__,
        "py_bdq_qc": library_version(),
        "BDQ baseline": f"{BDQ_BASELINE['repository']} {BDQ_BASELINE['commit']}",
        INPUT_NAME: input_path.name,
        INPUT_HASH: file_sha256(input_path),
    }
    if replay:
        names = ", ".join(sorted(item.partition("=")[0] for item in replay))
        items["Providers"] = (
            f"recorded responses for {names} (development only, not provenance of the data)"
        )
    else:
        items["Providers"] = (
            f"cached live providers, bound only for {', '.join(sorted(live))} (development)"
            if live
            else "each Test's own source authority, through the library's cached live providers"
        )
    if measure_phase:
        items["Measure phase"] = measure_phase
    items.update(settings or {})
    return items
