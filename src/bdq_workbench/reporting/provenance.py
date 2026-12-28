"""The provenance every report carries: versions, inputs, settings and date."""

import hashlib
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path

from bdq_qc.baseline import BDQ_BASELINE

from .. import __version__

DATE = "Generated"
INPUT_NAME = "Input file"
INPUT_HASH = "Input SHA-256"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
        items["Providers"] = "cached live providers" + (
            f" restricted to {', '.join(sorted(live))}" if live else ""
        )
    if measure_phase:
        items["Measure phase"] = measure_phase
    items.update(settings or {})
    return items
