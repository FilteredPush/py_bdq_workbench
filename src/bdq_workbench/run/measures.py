"""MultiRecord Measures: aggregate a run's typed Responses through the library.

The rule for each Measure (count, completeness, empty-set behavior) is the
library's. The workbench only selects the Responses of the aggregated Test, in
one phase, and passes them as typed ``SourcedResponse`` envelopes (the Test's GUID and
the record number) through ``Registry.run_measure``, never as strings.

``MeasureAccumulator`` does the same without keeping the Responses: see its docstring.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from bdq_qc.ffdq import (
    ComplianceValue,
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


_UNREADY = {
    MeasureState.NO_IMPLEMENTATION: "no implementation of this Measure is installed",
    MeasureState.UNKNOWN: "not a Measure of the pinned standard",
}


def _unready(spec: MeasureSpec, phase: str) -> MeasureResult:
    reason = (
        f"{spec.aggregated_label} could not run"
        if spec.state is MeasureState.VALIDATION_UNABLE
        else _UNREADY[spec.state]
    )
    return MeasureResult(
        spec.label,
        spec.guid,
        spec.version,
        spec.aggregated_label,
        phase,
        0,
        UNABLE_TO_RUN,
        None,
        reason,
    )


def _evaluate(
    specs: Sequence[MeasureSpec],
    phase: str,
    run: Callable[[MeasureSpec], tuple[DQResponse[Any], int]],
) -> list[MeasureResult]:
    """One result per spec, in order; ``run`` gives the Measure's Response and its input count."""
    results: list[MeasureResult] = []
    for spec in specs:
        if spec.state is not MeasureState.READY:
            results.append(_unready(spec, phase))
            continue
        base = (spec.label, spec.guid, spec.version, spec.aggregated_label, phase)
        try:
            response, inputs = run(spec)
        except _Inputs as error:  # a binding defect, never a scientific result
            results.append(
                MeasureResult(
                    *base, error.inputs, ERROR, None, f"{type(error.cause).__name__}: {error.cause}"
                )
            )
            continue
        results.append(
            MeasureResult(
                *base, inputs, _plain(response.status), _plain(response.result), response.comment
            )
        )
    return results


class _Inputs(Exception):
    """A collection error with the number of Responses that were being aggregated."""

    def __init__(self, cause: ResponseCollectionError, inputs: int) -> None:
        super().__init__(str(cause))
        self.cause, self.inputs = cause, inputs


def evaluate_measures(
    specs: Sequence[MeasureSpec],
    collected: Mapping[str, Sequence[SourcedResponse]],
    registry: Registry,
    phase: str,
) -> list[MeasureResult]:
    """Run each ready Measure on the Responses collected for its Test, in the given order."""

    def run(spec: MeasureSpec) -> tuple[DQResponse[Any], int]:
        responses = list(collected.get(spec.aggregated_guid, ()))
        try:
            response = registry.run_measure(spec.guid, responses)
        except ResponseCollectionError as error:
            raise _Inputs(error, len(responses)) from error
        assert isinstance(response, DQResponse)
        return response, len(responses)

    return _evaluate(specs, phase, run)


COUNT_RULE = "count_compliant"
# Rules of the library's generic aggregation that depend only on which distinct Responses
# occur (all, any), not on how often; ``count_compliant`` also on how often COMPLIANT occurs.
SET_RULES = frozenset(
    {
        "complete_if_all_compliant",
        "complete_if_all_compliant_or_internal_prerequisites_not_met",
    }
)
STREAMING_RULES = SET_RULES | {COUNT_RULE}
_INDEX = re.compile(r"^Response (\d+)")


@dataclass
class _Seen:
    """The distinct typed Responses of one Test, how often each occurred, and where first."""

    total: int = 0
    distinct: dict[Any, list[Any]] = field(default_factory=dict)  # key -> [response, n, first]
    whole: list[SourcedResponse] | None = None  # every Response, for a rule not known here


def _state(response: DQResponse[Any]) -> Any:
    result = response.result
    try:
        hash(result)
    except TypeError:
        result = repr(result)
    return (response.status, result)


class MeasureAccumulator:
    """MultiRecord Measures over a stream of typed Responses, in memory that does not grow with it.

    The library's rules (``multirecord_measures()``) reduce a Test's Responses to how many of
    each distinct (status, result) there are: "complete if all compliant" and its variant
    ignore repeats, and "count compliant" adds up the repeats of COMPLIANT. The accumulator
    keeps one Response per distinct state and its count, passes the distinct Responses to the
    library's ``Registry.run_measure`` (so the library still validates them and decides the
    result) and, for the count rule only, replaces the library's count of those few
    Responses with the count of all of them. A Measure whose rule is not one of these keeps
    the Responses whole and goes through the library unchanged, so a rule the library adds
    later is slower and larger, never wrong. Responses are added in run order; the record
    identity is not needed because the workbench gives each record one Response per Test.
    """

    def __init__(self, specs: Sequence[MeasureSpec], registry: Registry, phase: str) -> None:
        self.specs = list(specs)
        self.registry = registry
        self.phase = phase
        self.rules = {m.guid: m.rule for m in multirecord_measures()}
        self._seen: dict[str, _Seen] = {}
        for spec in self.specs:
            if spec.state is MeasureState.READY:
                seen = self._seen.setdefault(spec.aggregated_guid, _Seen())
                if self.rules.get(spec.guid) not in STREAMING_RULES:
                    seen.whole = []

    @property
    def wanted(self) -> frozenset[str]:
        """The Tests whose Responses are fed in (with the phase given at construction)."""
        return frozenset(self._seen)

    @property
    def whole(self) -> frozenset[str]:
        """The Tests whose Responses must be fed one by one, with record numbers."""
        return frozenset(g for g, s in self._seen.items() if s.whole is not None)

    def add(
        self, guid: str, response: DQResponse[Any], n: int = 1, record: int | None = None
    ) -> None:
        """Count ``n`` identical Responses of the Test ``guid``; ``record`` for a whole one."""
        seen = self._seen.get(guid)
        if seen is None:
            return
        key = _state(response)
        entry = seen.distinct.get(key)
        if entry is None:
            seen.distinct[key] = [response, n, seen.total]
        else:
            entry[1] += n
        seen.total += n
        if seen.whole is not None:
            assert n == 1 and record is not None, "a whole collection needs each Response"
            seen.whole.append(SourcedResponse(guid, response, str(record)))

    def results(self) -> list[MeasureResult]:
        def run(spec: MeasureSpec) -> tuple[DQResponse[Any], int]:
            seen = self._seen[spec.aggregated_guid]
            rule = self.rules.get(spec.guid)
            if rule not in STREAMING_RULES:
                assert seen.whole is not None
                return self._library(spec, seen.whole, seen.total), seen.total
            entries = list(seen.distinct.values())
            sample = [SourcedResponse(spec.aggregated_guid, e[0]) for e in entries]
            try:
                response = self._library(spec, sample, seen.total)
            except _Inputs as error:  # the index is that of the Response in the whole stream
                match = _INDEX.match(str(error.cause))
                if match is not None:
                    first = entries[int(match.group(1))][2]
                    message = _INDEX.sub(f"Response {first}", str(error.cause), count=1)
                    error = _Inputs(ResponseCollectionError(message), seen.total)
                raise error from None
            if rule == COUNT_RULE:
                compliant = sum(e[1] for e in entries if e[0].result is ComplianceValue.COMPLIANT)
                response = replace(response, result=compliant)
            return response, seen.total

        return _evaluate(self.specs, self.phase, run)

    def _library(
        self, spec: MeasureSpec, responses: list[SourcedResponse], total: int
    ) -> DQResponse[Any]:
        try:
            response = self.registry.run_measure(spec.guid, responses)
        except ResponseCollectionError as error:
            raise _Inputs(error, total) from error
        assert isinstance(response, DQResponse)
        return response
