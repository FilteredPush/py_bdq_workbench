"""MultiRecord Measures: aggregate a run's typed Responses through the library.

The rule for each Measure (count, completeness, empty-set behavior) is the
library's. The workbench only selects the Responses of the aggregated Test, in
one phase, and passes them as typed ``SourcedResponse`` envelopes (the Test's GUID and
the record number) through ``Registry.run_measure``, never as strings.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from bdq_qc.ffdq import (
    DQResponse,
    Registry,
    ResponseCollectionError,
    SourcedResponse,
    multirecord_measures,
)

from ..policy import PlannedTest
from .binding import Binding, Unable
from .execute import ERROR, UNABLE_TO_RUN, _plain


class MeasureState(str, Enum):
    READY = "READY"
    NO_IMPLEMENTATION = "NO_IMPLEMENTATION"
    VALIDATION_UNABLE = "VALIDATION_UNABLE"  # the aggregated Test cannot run here
    UNKNOWN = "UNKNOWN"  # not a Measure of the pinned standard


@dataclass(frozen=True)
class MeasureSpec:
    label: str
    guid: str
    version: str
    aggregated_guid: str
    aggregated_label: str
    state: MeasureState
    aggregated_selected: bool

    @property
    def empty_set_risk(self) -> bool:
        """The Measure is selected without its Test, so its input set would be empty."""
        return not self.aggregated_selected


@dataclass(frozen=True)
class MeasureResult:
    label: str
    guid: str
    version: str
    aggregated_label: str
    phase: str
    inputs: int
    status: str
    result: Any
    comment: str


def plan_measures(
    selected: Sequence[PlannedTest],
    registry: Registry,
    items: Sequence[Binding | Unable],
) -> tuple[list[MeasureSpec], list[str]]:
    """Specs for the selected Measures, and warnings about incomplete selections."""
    table = {m.guid: m for m in multirecord_measures()}
    running = {i.info.guid for i in items if isinstance(i, Binding)}
    unable = {i.guid for i in items if isinstance(i, Unable)}
    specs: list[MeasureSpec] = []
    warnings: list[str] = []
    for test in selected:
        measure = table.get(test.guid)
        if measure is None:
            specs.append(
                MeasureSpec(test.label, test.guid, "", "", "", MeasureState.UNKNOWN, False)
            )
            continue
        selected_test = measure.aggregated_guid in running or measure.aggregated_guid in unable
        if measure.aggregated_guid in unable:
            state = MeasureState.VALIDATION_UNABLE
        elif registry.find(measure.guid) is None:
            state = MeasureState.NO_IMPLEMENTATION
        else:
            state = MeasureState.READY
        spec = MeasureSpec(
            measure.label,
            measure.guid,
            measure.version,
            measure.aggregated_guid,
            measure.aggregated_label,
            state,
            selected_test,
        )
        specs.append(spec)
        if not selected_test:
            warnings.append(
                f"{measure.label} is selected without {measure.aggregated_label}; "
                "the set of Responses it aggregates is empty"
            )
    return specs, warnings


def needed_guids(specs: Sequence[MeasureSpec]) -> set[str]:
    return {s.aggregated_guid for s in specs if s.state is MeasureState.READY}


def evaluate_measures(
    specs: Sequence[MeasureSpec],
    collected: Mapping[str, Sequence[SourcedResponse]],
    registry: Registry,
    phase: str,
) -> list[MeasureResult]:
    """Run each ready Measure on the Responses collected for its Test, in the given order."""
    results: list[MeasureResult] = []
    for spec in specs:
        reasons = {
            MeasureState.NO_IMPLEMENTATION: "no implementation of this Measure is installed",
            MeasureState.VALIDATION_UNABLE: f"{spec.aggregated_label} could not run",
            MeasureState.UNKNOWN: "not a Measure of the pinned standard",
        }
        if spec.state is not MeasureState.READY:
            results.append(
                MeasureResult(
                    spec.label,
                    spec.guid,
                    spec.version,
                    spec.aggregated_label,
                    phase,
                    0,
                    UNABLE_TO_RUN,
                    None,
                    reasons[spec.state],
                )
            )
            continue
        responses = list(collected.get(spec.aggregated_guid, ()))
        try:
            response = registry.run_measure(spec.guid, responses)
        except ResponseCollectionError as error:  # a binding defect, never a scientific result
            results.append(
                MeasureResult(
                    spec.label,
                    spec.guid,
                    spec.version,
                    spec.aggregated_label,
                    phase,
                    len(responses),
                    ERROR,
                    None,
                    f"{type(error).__name__}: {error}",
                )
            )
            continue
        assert isinstance(response, DQResponse)
        results.append(
            MeasureResult(
                spec.label,
                spec.guid,
                spec.version,
                spec.aggregated_label,
                phase,
                len(responses),
                _plain(response.status),
                _plain(response.result),
                response.comment,
            )
        )
    return results
