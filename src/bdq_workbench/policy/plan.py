"""The Tests a Use Case selects, and what the workbench can do with each."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum

from bdq_qc.ffdq import Registry, StandardTest, standard_tests

from .definitions import Definitions, Policy, UseCase

_ORDER = {"ValidationPolicy": 0, "IssuePolicy": 1, "AmendmentPolicy": 2, "MeasurementPolicy": 3}


class TestStatus(str, Enum):
    __test__ = False  # not a pytest class

    RUNNABLE = "RUNNABLE"  # a SingleRecord Test with an implementation
    UNIMPLEMENTED = "UNIMPLEMENTED"  # no implementation: reported as UNABLE_TO_RUN
    MULTIRECORD = "MULTIRECORD"  # a Measure over Responses; assembled from W5
    UNKNOWN = "UNKNOWN"  # the Policy names a GUID the standard does not list


@dataclass(frozen=True)
class PlannedTest:
    label: str
    guid: str
    kind: str  # Validation, Issue, Amendment or Measure
    policy: str  # Policy kind it came from
    status: TestStatus


@dataclass(frozen=True)
class TestPlan:
    use_case: UseCase
    policies: tuple[Policy, ...]
    tests: tuple[PlannedTest, ...] = field(default=())

    def with_status(self, *statuses: TestStatus) -> tuple[PlannedTest, ...]:
        return tuple(t for t in self.tests if t.status in statuses)

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for test in self.tests:
            counts[test.status.value] = counts.get(test.status.value, 0) + 1
        return counts


def _status(standard: StandardTest | None, registry: Registry) -> TestStatus:
    if standard is None:
        return TestStatus.UNKNOWN
    if standard.resource_type != "SingleRecord":
        return TestStatus.MULTIRECORD
    return TestStatus.RUNNABLE if registry.find(standard.guid) else TestStatus.UNIMPLEMENTED


def build_plan(
    definitions: Definitions,
    use_case: UseCase,
    registry: Registry,
    kinds: Iterable[str] | None = None,
) -> TestPlan:
    """The Tests of the Use Case's Policies, ordered by Policy kind then label.

    ``kinds`` limits the Policy kinds (for example only ``ValidationPolicy``).
    """
    wanted = set(kinds) if kinds is not None else None
    by_guid = {t.guid: t for t in standard_tests()}
    policies = tuple(
        p
        for p in sorted(definitions.policies_for(use_case), key=lambda p: _ORDER.get(p.kind, 9))
        if wanted is None or p.kind in wanted
    )
    planned: dict[str, PlannedTest] = {}
    for policy in policies:
        for guid in policy.test_guids:
            if guid in planned:
                continue
            standard = by_guid.get(guid)
            planned[guid] = PlannedTest(
                standard.label if standard else guid,
                guid,
                standard.kind if standard else "Unknown",
                policy.kind,
                _status(standard, registry),
            )
    ordered = sorted(planned.values(), key=lambda t: (_ORDER.get(t.policy, 9), t.label))
    return TestPlan(use_case, policies, tuple(ordered))
