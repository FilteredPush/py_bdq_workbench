import json
from pathlib import Path

import pytest
from bdq_qc.baseline import BDQ_BASELINE
from bdq_qc.ffdq import discover, multirecord_measures, standard_tests

from bdq_workbench.cli import main
from bdq_workbench.policy import TestStatus, build_plan, load_definitions, packaged_provenance
from bdq_workbench.run import UNABLE_TO_RUN
from conformance import AUTHORITY_FILES

DEFS = load_definitions()
REG = discover()


def test_packaged_baseline_matches_the_pin():
    assert packaged_provenance()["baseline_commit"] == BDQ_BASELINE["commit"]


def test_use_cases_and_policy_sizes():
    assert [u.name for u in DEFS.use_cases] == [
        "Alien-Species",
        "Spatial-Temporal_Patterns",
        "Species-Distribution-Modeling-Trees",
        "Taxon-Management",
    ]
    sizes = {
        p.kind: len(p.test_guids) for p in DEFS.policies_for(DEFS.find_use_case("Alien-Species"))
    }
    assert sizes == {
        "ValidationPolicy": 32,
        "IssuePolicy": 2,
        "AmendmentPolicy": 10,
        "MeasurementPolicy": 64,
    }


@pytest.mark.parametrize(
    "text",
    [
        "Spatial-Temporal_Patterns",
        "spatial-temporal patterns",
        "Spatial-Temporal Patterns",
        "http://rs.tdwg.org/bdquc/terms/Spatial-Temporal_Patterns",
        "https://rs.tdwg.org/bdquc/terms/version/Spatial-Temporal_Patterns-2026-11-22",
    ],
)
def test_find_use_case_forms(text):
    assert DEFS.find_use_case(text).name == "Spatial-Temporal_Patterns"


def test_unknown_use_case():
    with pytest.raises(KeyError, match="Alien-Species"):
        DEFS.find_use_case("nope")


def test_plan_covers_every_policy_test_with_standard_labels():
    known = {t.guid: t for t in standard_tests()}
    for use_case in DEFS.use_cases:
        plan = build_plan(DEFS, use_case, REG)
        expected = {g for p in plan.policies for g in p.test_guids}
        assert {t.guid for t in plan.tests} == expected
        assert TestStatus.UNKNOWN not in {t.status for t in plan.tests}
        assert all(t.label == known[t.guid].label for t in plan.tests)
        measures = {t.guid for t in plan.with_status(TestStatus.MULTIRECORD)}
        assert measures == {g for g in expected if known[g].resource_type == "MultiRecord"}


def test_plan_kinds_and_order():
    plan = build_plan(DEFS, DEFS.find_use_case("Alien-Species"), REG, kinds=["ValidationPolicy"])
    assert len(plan.tests) == 32
    assert [t.label for t in plan.tests] == sorted(t.label for t in plan.tests)


def test_cli_use_cases_listing(capsys):
    assert main(["use-cases"]) == 0
    assert (
        "Alien-Species\tAlien-Species\tAmendment=10, Issue=2, Measurement=64, Validation=32"
        in capsys.readouterr().out
    )


def test_cli_use_case_run_matches_the_policy(tmp_path, capsys):
    data = tmp_path / "d.csv"
    data.write_text("occurrenceID,basisOfRecord\nA,PreservedSpecimen\n", encoding="utf-8")
    out = tmp_path / "o.jsonl"
    argv = ["run", str(data), "--use-case", "Alien-Species", "-o", str(out)]
    for name, path in AUTHORITY_FILES.items():
        argv += ["--replay", f"{name}={path}"]
    assert main(argv) == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    plan = build_plan(DEFS, DEFS.find_use_case("Alien-Species"), REG)
    expected = plan.with_status(TestStatus.RUNNABLE, TestStatus.UNIMPLEMENTED)
    assert {r["label"] for r in rows} == {t.label for t in expected}
    assert {r["phase"] for r in rows} == {"PRE_AMENDMENT", "AMENDMENT", "POST_AMENDMENT"}
    unable = {r["label"] for r in rows if r["status"] == UNABLE_TO_RUN}
    assert unable == {t.label for t in plan.with_status(TestStatus.UNIMPLEMENTED)}
    assert ("could not run" in capsys.readouterr().out) == bool(unable)


def _use_case_with_unable_measures():
    # Derived from the registry, so it follows the library as it implements more Tests.
    for use_case in DEFS.use_cases:
        plan = build_plan(DEFS, use_case, REG)
        unimplemented = {t.guid for t in plan.with_status(TestStatus.UNIMPLEMENTED)}
        multirecord = {t.guid for t in plan.with_status(TestStatus.MULTIRECORD)}
        unable = [
            m.label
            for m in multirecord_measures()
            if m.guid in multirecord and m.aggregated_guid in unimplemented
        ]
        if unable:
            return use_case.name, unable
    return None


def test_cli_preflight_does_not_write(tmp_path, capsys):
    found = _use_case_with_unable_measures()
    if found is None:
        pytest.skip("the library implements every Test of every Use Case")
    name, unable = found
    data = tmp_path / "d.csv"
    data.write_text("basisOfRecord\nA\n", encoding="utf-8")
    out = tmp_path / "o.jsonl"
    assert main(["run", str(data), "--use-case", name, "--preflight", "-o", str(out)]) == 0
    assert not out.exists()
    text = capsys.readouterr().out
    assert "VALIDATION_BASISOFRECORD_NOTEMPTY: BOUND" in text
    assert all(f"{label}: VALIDATION_UNABLE" in text for label in unable)


def test_cli_unknown_use_case(tmp_path, capsys):
    data = tmp_path / "d.csv"
    data.write_text("a\n1\n", encoding="utf-8")
    assert main(["run", str(data), "--use-case", "nope"]) == 2
    assert "unknown Use Case" in capsys.readouterr().err


def test_definitions_from_files():
    root = Path(__file__).resolve().parents[1] / "src/bdq_workbench/data"
    custom = load_definitions([root / "bdquc.ttl", root / "bdqtest.ttl"])
    assert len(custom.policies) == len(DEFS.policies)
