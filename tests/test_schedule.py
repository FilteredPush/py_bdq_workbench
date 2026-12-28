"""W8: distinct-tuple deduplication and the thread scheduler give the serial per-record output."""

import hashlib
import threading
from pathlib import Path
from typing import Annotated

import pytest
from bdq_qc.ffdq import (
    ActedUpon,
    AmendmentValue,
    ComplianceValue,
    DQResponse,
    Registry,
    ResultState,
    amendment,
    validation,
)

from bdq_workbench.cli import main
from bdq_workbench.ingest import read_delimited
from bdq_workbench.run import bind_test, execute
from bdq_workbench.terms import TermResolver
from conformance import EXTRACT, FIXTURE, read_rows, replayed_selection
from test_real_measures import write_dataset

REPLAY = f"gbif-vocabularies={FIXTURE}"
CONFIGS = {"serial": ["--no-dedup"], "dedup": [], "threads": ["--workers", "4"]} | {
    "threads-no-dedup": ["--workers", "4", "--no-dedup"]
}
OUTPUTS = ("-o", "--changes", "--amended-csv", "--measures", "--summary", "--report", "--rdf")
V = "https://rs.tdwg.org/bdqtest/terms/version/{}-2026-01-01"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_all(
    tmp_path: Path, rows: list[dict[str, str]], configs: dict[str, list[str]] = CONFIGS
) -> dict[str, dict[str, str]]:
    """Run every implemented Test under each configuration; the digest of every output."""
    data = tmp_path / "data.csv"
    write_dataset(data, rows)
    found: dict[str, dict[str, str]] = {}
    for name, extra in configs.items():
        out = tmp_path / name
        out.mkdir()
        paths = {o: out / f"x{o.strip('-')}.out" for o in OUTPUTS}
        argv = [
            "run",
            str(data),
            "--tests",
            replayed_selection(),
            "--replay",
            REPLAY,
            "--report-date",
            "d",
        ]
        for option, path in paths.items():
            argv += [option, str(path)]
        assert main([*argv, *extra]) == 0, name
        found[name] = {o: digest(p) for o, p in paths.items()}
    return found


def repeated(rows: list[dict[str, str]], times: int) -> list[dict[str, str]]:
    """The rows several times over in a scrambled but fixed order, so tuples recur."""
    n = len(rows)
    return [rows[(i * 7) % n] for i in range(n * times)]


@pytest.mark.parametrize("name,times", [("tg2-extract", 1), ("synthetic-repetitive", 3)])
def test_every_configuration_writes_identical_outputs(tmp_path, name, times):
    rows = repeated(read_rows(EXTRACT), times) if times > 1 else read_rows(EXTRACT)
    found = run_all(tmp_path, rows)
    baseline = found["serial"]
    assert set(baseline) == set(OUTPUTS)
    for config, digests in found.items():
        assert digests == baseline, (name, config)


def test_dedup_and_pool_equal_per_record_runs_for_any_chunk(tmp_path):
    rows = repeated(read_rows(EXTRACT), 2)
    data = tmp_path / "data.csv"
    write_dataset(data, rows)
    dataset = read_delimited(data, TermResolver())
    registry = FAKES
    items = [bind_test(registry.info(g), dataset.terms) for g in registry.labels()]
    want = list(execute(dataset, items, registry, dedup=False))
    for workers, dedup, chunk in [(1, True, 1), (3, True, 5), (3, False, 5), (8, True, 1000)]:
        got = list(execute(dataset, items, registry, workers=workers, dedup=dedup, chunk=chunk))
        assert got == want, (workers, dedup, chunk)
    assert [r.record for r in want] == sorted(r.record for r in want)


CALLS: list[tuple[str, str | None]] = []
LOCK = threading.Lock()
KEEP = "00000000-0000-0000-0000-000000000011"
FIX = "00000000-0000-0000-0000-000000000012"
BOOM = "00000000-0000-0000-0000-000000000013"


@validation(label="VALIDATION_COUNTRY_FAKE", guid=KEEP, version=V.format(KEEP), specification="s")
def country_ok(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[ComplianceValue]:
    with LOCK:
        CALLS.append(("ok", country))
    return DQResponse(
        ResultState.RUN_HAS_RESULT,
        ComplianceValue.COMPLIANT if country == "Peru" else ComplianceValue.NOT_COMPLIANT,
    )


@amendment(label="AMENDMENT_COUNTRY_FAKE", guid=FIX, version=V.format(FIX), specification="s")
def country_fix(
    country: Annotated[str | None, ActedUpon("dwc:country")],
) -> DQResponse[AmendmentValue]:
    with LOCK:
        CALLS.append(("fix", country))
    if country == "peru":
        return DQResponse(ResultState.AMENDED, {"dwc:country": "Peru"})
    return DQResponse(ResultState.NOT_AMENDED)


@validation(label="VALIDATION_YEAR_FAKE", guid=BOOM, version=V.format(BOOM), specification="s")
def year_boom(
    year: Annotated[str | None, ActedUpon("dwc:year")],
) -> DQResponse[ComplianceValue]:
    if year == "1999":
        raise RuntimeError("no such year")
    return DQResponse(ResultState.RUN_HAS_RESULT, ComplianceValue.COMPLIANT)


FAKES = Registry([country_ok, country_fix, year_boom])


def fake_dataset(tmp_path: Path):
    countries = ["Peru", "peru", "Chile", "", "Peru", "peru"] * 10
    years = ["1999", "2000"] * 30
    text = "dwc:country,dwc:year\n" + "".join(
        f"{c},{y}\n" for c, y in zip(countries, years, strict=True)
    )
    path = tmp_path / "fake.csv"
    path.write_text(text, encoding="utf-8")
    return read_delimited(path, TermResolver())


@pytest.mark.parametrize("workers", [1, 4])
def test_each_test_runs_once_per_distinct_tuple_and_amendments_stay_correct(tmp_path, workers):
    dataset = fake_dataset(tmp_path)
    items = [bind_test(FAKES.info(g), dataset.terms) for g in FAKES.labels()]
    CALLS.clear()
    got = list(execute(dataset, items, FAKES, workers=workers))
    kinds = {k for k, _ in CALLS}
    assert kinds == {"ok", "fix"}
    # PRE: Peru, peru, Chile and empty; the amended "peru" is the already seen "Peru" in POST
    assert sorted(v or "" for k, v in CALLS if k == "fix") == ["", "Chile", "Peru", "peru"]
    assert sorted(v or "" for k, v in CALLS if k == "ok") == ["", "Chile", "Peru", "peru"]
    CALLS.clear()
    assert got == list(execute(dataset, items, FAKES, dedup=False))
    assert len(CALLS) > 40


@pytest.mark.parametrize("workers,dedup", [(1, True), (4, True), (4, False)])
def test_a_raising_test_does_not_disturb_other_records(tmp_path, workers, dedup):
    dataset = fake_dataset(tmp_path)
    items = [bind_test(FAKES.info(g), dataset.terms) for g in FAKES.labels()]
    got = [
        r
        for r in execute(dataset, items, FAKES, workers=workers, dedup=dedup)
        if r.label == "VALIDATION_YEAR_FAKE" and r.phase == "PRE_AMENDMENT"
    ]
    assert len(got) == 60
    assert {r.status for r in got[0::2]} == {
        "INTERNAL_PREREQUISITES_NOT_MET"
    }  # the library's guard
    assert {r.status for r in got[1::2]} == {"RUN_HAS_RESULT"}
