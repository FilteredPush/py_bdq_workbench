"""Development conformance: workbench Responses against ``bdq-run`` on the same inputs.

Both tools are given the rows of a TG2 validation CSV for every implemented
SingleRecord Test, with the same recorded provider fixture (strict replay). The
workbench is fed one dataset per (Test, Parameter values) group, as it runs a
dataset, not as ``bdq-run`` runs a row; each Response is matched to its row by
``dataID`` and Test label.

Normalization (the same on both sides): a Response becomes
``(status, result)`` where ``result`` is the empty string for no result, the
canonical JSON (sorted keys) for the AMENDED and FILLED_IN statuses, and the
string otherwise. The SingleRecord counting Measures (``MEASURE_AMENDMENTS_PROPOSED`` and the
three ``MEASURE_VALIDATIONTESTS_*``) are excluded from the workbench run on these rows: their
input is a simulated list of Responses in the data, not a record the workbench could produce
(it counts the Responses of its own run, see ``tests/test_counting_measures.py``). For them the
workbench side calls the library Measure with the same parsed list, so the check covers the
Measure registration and the normalization, not the workbench's own feeding. Free-text
comments are not compared (``bdq-run`` does not write them); Response
order, provenance and phase are not compared.

Run as a script for the full reference CSV:
``python tests/conformance.py [CSV]``; it exits 1 on any difference.
"""

import csv
import io
import json
import sys
from collections.abc import Mapping, Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from bdq_qc.ffdq import discover, multirecord_measures, parse_response_list
from bdq_qc.runner import main as bdq_run

from bdq_workbench.cli import main as workbench
from bdq_workbench.run.binding import is_counting_measure

HERE = Path(__file__).parent
FIXTURE = HERE / "fixtures" / "gbif_vocabularies.json"
EXTRACT = HERE / "fixtures" / "tg2_validation_extract.csv"
REFERENCE = (
    HERE.parent.parent / "bdq/tg2/_review/docs/guide/implementers/TG2_test_validation_data.csv"
)
DATA_PREFIXES = ("dwc:", "dc:", "dcterms:")

Normalized = tuple[str, str]


def normalize(status: str, result: object) -> Normalized:
    if result is None or result == "":
        return status, ""
    if status in ("AMENDED", "FILLED_IN"):
        value = json.loads(result) if isinstance(result, str) else result
        return status, json.dumps(value, sort_keys=True, ensure_ascii=False)
    return status, str(result)


def read_rows(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


REPLAYED = {"gbif-vocabularies"}  # the providers the pinned fixture answers


def implemented_labels() -> list[str]:
    """SingleRecord Tests whose providers the pinned fixture covers.

    Tests added to the library later that need other providers are left out, so a
    growing library does not break runs that replay only the pinned fixture.
    """
    registry = discover()
    return sorted(
        label
        for label in registry.labels()
        if registry.info(label).resource_type == "SingleRecord"
        and set(registry.info(label).providers) <= REPLAYED
    )


def replayed_selection() -> str:
    """The ``--tests`` value for what ``all`` selects, restricted to ``implemented_labels``."""
    registry = discover()
    labels = implemented_labels()
    guids = {registry.info(label).guid for label in labels}
    measures = [m.label for m in multirecord_measures() if m.aggregated_guid in guids]
    return ",".join([*labels, *measures])


def run_bdq_run(
    csv_path: Path, labels: Sequence[str], out: Path
) -> dict[tuple[str, str], Normalized]:
    argv = [str(csv_path), "-o", str(out), "--replay", f"gbif-vocabularies={FIXTURE}"]
    for label in labels:
        argv += ["-l", label]
    with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
        bdq_run(argv)  # the exit status reports mismatches with the CSV, not run failures
    results: dict[tuple[str, str], Normalized] = {}
    for line in out.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        results[(record["dataID"], record["Label"])] = normalize(
            record["Response.status"], record["Response.result"]
        )
    return results


def is_counting(label: str) -> bool:
    return is_counting_measure(discover().info(label))


def run_counting(
    rows: Sequence[Mapping[str, str]], labels: Sequence[str]
) -> dict[tuple[str, str], Normalized]:
    """Counting Measures fed the simulated Response list of each row, through the library."""
    registry = discover()
    results: dict[tuple[str, str], Normalized] = {}
    for label in labels:
        info = registry.info(label)
        argument = next(a for a in info.arguments if a.role == "ActedUpon")
        function = registry.lookup(label)
        for row in rows:
            if row["Label"] == label:
                responses = parse_response_list(row.get(argument.term))
                response = function(**{argument.name: responses})
                results[(row["dataID"], label)] = normalize(response.status.value, response.result)
    return results


def run_workbench(
    rows: Sequence[Mapping[str, str]], labels: Sequence[str], work: Path
) -> dict[tuple[str, str], Normalized]:
    """Run each Test on the rows of its label, one dataset per Parameter setting."""
    counting = [label for label in labels if is_counting(label)]
    labels = [label for label in labels if not is_counting(label)]
    infos = {label: discover().info(label) for label in labels}
    columns = [c for c in rows[0] if c.startswith(DATA_PREFIXES)]
    results = run_counting(rows, counting)
    for label in labels:
        parameters = infos[label].terms("Parameter")
        groups: dict[tuple[tuple[str, str], ...], list[Mapping[str, str]]] = {}
        for row in rows:
            if row["Label"] != label:
                continue
            given = tuple((t, row[t]) for t in parameters if row.get(t))
            groups.setdefault(given, []).append(row)
        for number, (given, members) in enumerate(sorted(groups.items())):
            stem = work / f"{label}-{number}"
            data = stem.with_suffix(".csv")
            with open(data, "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows([[m.get(c, "") for c in columns] for m in members])
            out = stem.with_suffix(".jsonl")
            argv = ["run", str(data), "--tests", label, "-o", str(out)]
            argv += ["--replay", f"gbif-vocabularies={FIXTURE}"]
            argv += [f"--param={term}={value}" for term, value in given]
            with redirect_stdout(io.StringIO()):
                status = workbench(argv)
            assert status == 0, f"bdq-workbench failed for {label}"
            for line in out.read_text(encoding="utf-8").splitlines():
                response = json.loads(line)
                assert response["label"] == label
                member = members[response["record"] - 1]
                results[(member["dataID"], label)] = normalize(
                    response["status"], response["result"]
                )
    return results


def compare(csv_path: Path, work: Path) -> tuple[int, list[str]]:
    """The number of Responses compared, and a description of each difference."""
    rows = read_rows(csv_path)
    labels = [label for label in implemented_labels() if any(r["Label"] == label for r in rows)]
    expected = run_bdq_run(csv_path, labels, work / "bdq-run.jsonl")
    actual = run_workbench(rows, labels, work)
    differences = [
        f"dataID {key[0]} {key[1]}: workbench {actual.get(key)} bdq-run {expected.get(key)}"
        for key in sorted(set(expected) | set(actual), key=lambda k: (k[1], int(k[0])))
        if actual.get(key) != expected.get(key)
    ]
    return len(expected), differences


if __name__ == "__main__":
    import tempfile

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else REFERENCE
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as scratch:
        total, problems = compare(target, Path(scratch))
    print(f"{total} Responses compared, {len(problems)} differences")
    for problem in problems:
        print(problem)
    raise SystemExit(1 if problems else 0)
