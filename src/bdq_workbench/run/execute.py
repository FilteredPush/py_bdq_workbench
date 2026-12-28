"""The single-worker executor: every selected Test on every record, in order.

Output order depends only on record order and Test order.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from bdq_qc.ffdq import DQResponse, Registry, ResponseCollectionError, SourcedResponse

from ..model import Dataset, Record, SourceRef
from .binding import Binding, Unable, is_counting_measure
from .phases import (
    AMENDED_STATUSES,
    AMENDMENT,
    POST_AMENDMENT,
    PRE_AMENDMENT,
    Change,
    apply_proposal,
    order_amendments,
)
from .resilience import RunStats
from .schedule import DEFAULT_CHUNK, Call, Failure, Runner, Scheduling, invoke_test

UNABLE_TO_RUN = "UNABLE_TO_RUN"
ERROR = "ERROR"  # a Test raised or returned a non-Response; the run goes on


@dataclass(frozen=True)
class RecordResponse:
    """One Response for one record and one Test, with provenance."""

    record: int
    source: SourceRef | None
    label: str
    guid: str
    version: str
    kind: str
    status: str
    result: Any
    comment: str
    phase: str = PRE_AMENDMENT
    typed: Any = field(default=None, compare=False, repr=False)  # the DQResponse, for Measures


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    return value


def to_record_response(
    binding: Binding,
    number: int,
    source: SourceRef | None,
    response: Any,
    phase: str = PRE_AMENDMENT,
) -> RecordResponse:
    assert isinstance(response, DQResponse)
    info = binding.info
    return RecordResponse(
        number,
        source,
        info.label,
        info.guid,
        info.version,
        info.kind,
        _plain(response.status),
        _plain(response.result),
        response.comment,
        phase,
        response,
    )


@dataclass(frozen=True)
class RecordResult:
    """Everything that happened to one record: its Responses by phase and its final values."""

    record: int
    initial: Mapping[str, str | None]
    final: Mapping[str, str | None]
    responses: tuple[RecordResponse, ...]
    changes: tuple[Change, ...]


def _unable(item: Unable, number: int, source: SourceRef | None, phase: str) -> RecordResponse:
    return RecordResponse(
        number,
        source,
        item.label,
        item.guid,
        item.version,
        item.kind,
        UNABLE_TO_RUN,
        None,
        item.reason,
        phase,
    )


def _error(
    binding: Binding, number: int, source: SourceRef | None, phase: str, why: str
) -> RecordResponse:
    info = binding.info
    return RecordResponse(
        number, source, info.label, info.guid, info.version, info.kind, ERROR, None, why, phase
    )


def _is_amendment(item: Binding | Unable) -> bool:
    kind = item.info.kind if isinstance(item, Binding) else item.kind
    return kind == "Amendment"


def is_counting(item: Binding | Unable) -> bool:
    """A SingleRecord Measure: it counts the Responses of the Tests run on one record."""
    return isinstance(item, Binding) and is_counting_measure(item.info)


def _counted_kind(binding: Binding) -> str:
    """The kind of Test whose Responses the Measure counts, from its Acted Upon term."""
    term = next(a.term for a in binding.info.arguments if a.role == "ActedUpon")
    return "Amendment" if "AmendmentTests" in term else "Validation"


def count_responses(
    counting: Sequence[Binding],
    kind: str,
    responses: Sequence[RecordResponse],
    number: int,
    source: SourceRef | None,
    phase: str,
    registry: Registry,
) -> list[RecordResponse]:
    """Run the counting Measures of one kind on the record's Responses of that kind."""
    sourced = [
        SourcedResponse(r.guid, r.typed, str(number))
        for r in responses
        if r.kind == kind and r.typed is not None
    ]
    out: list[RecordResponse] = []
    for item in counting:
        if _counted_kind(item) != kind:
            continue
        argument = next(a.name for a in item.info.arguments if a.role == "ActedUpon")
        try:
            response = registry.lookup(item.info.guid)(**{argument: sourced})
            if not isinstance(response, DQResponse):
                raise TypeError(f"returned {type(response).__name__}, not a DQResponse")
        except (ResponseCollectionError, TypeError) as error:  # a binding defect, not a result
            out.append(_error(item, number, source, phase, f"{type(error).__name__}: {error}"))
        else:
            out.append(to_record_response(item, number, source, response, phase))
    return out


def process_record(
    number: int,
    source: SourceRef | None,
    values: Mapping[str, str | None],
    checks: Sequence[Binding | Unable],
    amendments: Sequence[Binding | Unable],
    registry: Registry,
    counting: Sequence[Binding] = (),
    call: Call | None = None,
) -> RecordResult:
    """One record through the phases. With no Amendments there is a single phase.

    Counting Measures run after the Tests of their phase, on that record's Responses
    only: Validations before and after amendment, Amendments in the amendment phase.
    A Test that was not run (not selected) is absent from the counted set.
    ``call`` runs one Test on the given values (default: directly on the registry); a
    caller can supply a memoizing one, which must return what the direct call would.
    """
    if call is None:

        def call(item: Binding, data: Mapping[str, str | None], number: int) -> Any:
            return invoke_test(registry, item, data)

    def run(
        items: Sequence[Binding | Unable], data: Mapping[str, str | None], phase: str
    ) -> Iterator[RecordResponse]:
        for item in items:
            if isinstance(item, Unable):
                yield _unable(item, number, source, phase)
            else:
                response = call(item, data, number)
                if isinstance(response, Failure):
                    yield _error(item, number, source, phase, response.why)
                else:
                    yield to_record_response(item, number, source, response, phase)

    def count(kind: str, responses: Sequence[RecordResponse], phase: str) -> list[RecordResponse]:
        return count_responses(counting, kind, responses, number, source, phase, registry)

    pre = list(run(checks, values, PRE_AMENDMENT))
    pre += count("Validation", pre, PRE_AMENDMENT)
    if not amendments:
        pre += count("Amendment", [], PRE_AMENDMENT)
        return RecordResult(number, values, values, tuple(pre), ())
    working: dict[str, str | None] = dict(values)
    changed_by: dict[str, tuple[str, str]] = {}
    changes: list[Change] = []
    amended: list[RecordResponse] = []
    for response in run(amendments, working, AMENDMENT):
        amended.append(response)
        if response.status in AMENDED_STATUSES and isinstance(response.result, dict):
            changes.extend(
                apply_proposal(number, response.label, response.result, working, changed_by)
            )
    amended += count("Amendment", amended, AMENDMENT)
    touched = any(c.applied for c in changes)
    if touched:
        post = list(run(checks, working, POST_AMENDMENT))
        post += count("Validation", post, POST_AMENDMENT)
    else:  # nothing changed, so the PRE Responses stand
        post = [replace(r, phase=POST_AMENDMENT) for r in pre]
    return RecordResult(number, values, working, tuple(pre + amended + post), tuple(changes))


def split_items(
    items: Sequence[Binding | Unable],
) -> tuple[list[Binding | Unable], list[Binding | Unable], list[str]]:
    """Validations and Issues in the given order, Amendments in dependency order, and cycles.

    Counting Measures are left out; see ``counting_items``.
    """
    checks = [i for i in items if not _is_amendment(i) and not is_counting(i)]
    amendments = [i for i in items if _is_amendment(i)]
    runnable = [a for a in amendments if isinstance(a, Binding)]
    ordered, cycle = order_amendments(runnable)
    unable = [a for a in amendments if isinstance(a, Unable)]
    return checks, [*ordered, *unable], cycle


def counting_items(items: Sequence[Binding | Unable]) -> list[Binding]:
    return [i for i in items if isinstance(i, Binding) and is_counting(i)]


def execute(
    dataset: Dataset,
    items: Sequence[Binding | Unable],
    registry: Registry,
    on_result: Callable[[RecordResult], None] | None = None,
    *,
    workers: int = 1,
    dedup: bool = True,
    chunk: int = DEFAULT_CHUNK,
    scheduling: Scheduling | None = None,
    stats: RunStats | None = None,
) -> Iterator[RecordResponse]:
    """Run the items on each record; yield the Responses in record and Test order.

    The Responses equal those of running every Test on every record directly, for any
    ``workers`` (threads), ``scheduling.processes`` and ``dedup`` (see ``schedule.py``).
    Records are read and their Responses yielded a chunk at a time, so memory does not
    grow with the input except through what the caller keeps. The per-record debugging
    run (``dedup`` off, one worker) calls the registry directly, without retries.
    """
    parallel = workers > 1 or (scheduling is not None and scheduling.processes > 1)
    checks, amendments, _ = split_items(items)
    counting = counting_items(items)
    runner = None
    if dedup or parallel:
        runner = Runner(registry, dedup, workers, scheduling, stats)
    try:
        for batch in _batches(dataset, chunk if parallel else 1):
            if runner is not None:
                runner.prepare(batch, checks, amendments)
            for record in batch:
                result = process_record(
                    record.number,
                    record.source,
                    record.values,
                    checks,
                    amendments,
                    registry,
                    counting,
                    runner.call if runner is not None else None,
                )
                if stats is not None:
                    stats.records += 1
                if on_result:
                    on_result(result)
                yield from result.responses
    finally:
        if runner is not None:
            runner.close()


def _batches(dataset: Dataset, size: int) -> Iterator[list[Record]]:
    batch: list[Record] = []
    for record in dataset.records():
        batch.append(record)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
