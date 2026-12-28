"""W9a: streaming Measure aggregation equals the library's run_measure over every Response."""

import random

import pytest
from bdq_qc.ffdq import (
    ComplianceValue,
    DQResponse,
    ResultState,
    SourcedResponse,
    discover,
    multirecord_measures,
)

from bdq_workbench.run import MeasureAccumulator, evaluate_measures
from bdq_workbench.run import measures as measures_module
from bdq_workbench.run.measures import STREAMING_RULES, MeasureSpec, MeasureState


def spec(measure):
    return MeasureSpec(
        measure.label,
        measure.guid,
        "v",
        measure.aggregated_guid,
        measure.aggregated_label,
        MeasureState.READY,
        True,
    )


def draw(rng, kind):
    pick = rng.random()
    if pick < 0.6:
        return DQResponse(ResultState.RUN_HAS_RESULT, ComplianceValue.COMPLIANT, "")
    if pick < 0.8:
        return DQResponse(ResultState.RUN_HAS_RESULT, ComplianceValue.NOT_COMPLIANT, "")
    if pick < 0.9:
        return DQResponse(ResultState.INTERNAL_PREREQUISITES_NOT_MET, None, "")
    return DQResponse(ResultState.EXTERNAL_PREREQUISITES_NOT_MET, None, "")


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("known", [True, False])
def test_accumulator_matches_run_measure_for_every_library_measure(seed, known, monkeypatch):
    if not known:  # a rule the library adds later takes the whole-Response path
        monkeypatch.setattr(measures_module, "STREAMING_RULES", frozenset())
    registry = discover()
    rng = random.Random(seed)
    measures = [m for m in multirecord_measures() if m.rule in STREAMING_RULES]
    specs = [spec(m) for m in measures]
    sizes = {s.aggregated_guid: rng.choice([0, 1, 2, 7, 60]) for s in specs}
    responses = {}
    for guid, n in sizes.items():
        responses[guid] = [SourcedResponse(guid, draw(rng, None), str(i + 1)) for i in range(n)]
    accumulator = MeasureAccumulator(specs, registry, "PRE")
    for guid, items in responses.items():
        for item in items:
            accumulator.add(guid, item.response, 1, int(item.record_id))
    assert accumulator.results() == evaluate_measures(specs, responses, registry, "PRE")
