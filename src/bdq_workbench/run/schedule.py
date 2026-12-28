"""Distinct-tuple deduplication and the parallel scheduler.

A SingleRecord Test reads only the terms it declares and its Parameters, so two
records with the same values for those terms get the same Response. ``Runner``
remembers the outcome per (Test, Parameters, input tuple), exact string equality
with no normalization, and a Test runs once per distinct tuple however many
records share it, in every phase: the PRE Responses of records an Amendment did
not touch are the POST Responses by the same key.

With several workers (threads, or processes with their own provider contexts) a
chunk of records is *prepared* first: the Tests the record loop will ask for are run
through the dispatcher (``dispatch.py``: resource lanes, throttling, retries), the
distinct tuples of the Tests dispatched round-robin so that no Test fills the pool.
Preparing only fills the memo; the record loop that builds the Responses is the same code as the
serial run and reads the memo (running anything missing inline), so the output
order depends only on record and Test order, never on scheduling, and a wrong
guess at what to prepare costs time, not correctness. Counting Measures are
cheap and depend on one record's Responses; they are never deduplicated.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import zip_longest
from typing import Any

from bdq_qc.ffdq import DQResponse, Registry

from ..model import Record
from .binding import Binding, Unable
from .dispatch import (
    Dispatcher,
    Executor,
    Failure,
    InlineExecutor,
    Key,
    Outcome,
    ProcessExecutor,
    RegistryFactory,
    RoutedExecutor,
    ThreadExecutor,
    Unit,
    call_unit,
)
from .phases import AMENDED_STATUSES, apply_proposal
from .resilience import CPU, LANES, NETWORK, Lane, RetryPolicy, RunStats, lane_limits

DEFAULT_CHUNK = 2000
MAX_MEMO = 500_000  # entries; the memo is emptied between chunks when it has grown past this
PROCESS_BATCH = 32  # units per task for the cpu lane in process mode: fewer, larger messages

Values = Mapping[str, str | None]
Call = Callable[[Binding, Values, int], Outcome]

__all__ = ["Call", "Failure", "Outcome", "Runner", "Scheduling", "invoke_test", "round_robin"]


@dataclass(frozen=True)
class Scheduling:
    """How Test calls are run beyond the thread count: processes, lanes and retries."""

    processes: int = 1
    factory: Callable[[], Registry] | None = None  # builds a worker's registry (picklable)
    start_method: str | None = None  # multiprocessing start method; None is the platform's
    network_limit: int | None = None  # concurrent network-lane calls (default: the workers)
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    lane_overrides: Mapping[str, str] = field(default_factory=dict)  # Test label or GUID -> lane
    local: bool = False  # the providers answer from recorded files: no Test needs the network lane


def invoke_test(registry: Registry, item: Binding, data: Values) -> Outcome:
    """Run one SingleRecord Test directly; a Test must not abort the run."""
    unit = Unit((), item.info.guid, tuple(sorted(item.parameters.items())), data)
    return call_unit(registry, unit)[0]


class Runner:
    """Memoizing, optionally parallel, Test calls with the signature of ``Call``."""

    def __init__(
        self,
        registry: Registry,
        dedup: bool = True,
        workers: int = 1,
        scheduling: Scheduling | None = None,
        stats: RunStats | None = None,
        *,
        dispatcher: Dispatcher | None = None,
    ) -> None:
        scheduling = scheduling or Scheduling()
        for lane in scheduling.lane_overrides.values():
            if lane not in LANES:
                raise ValueError(f"unknown lane {lane!r}; use {' or '.join(LANES)}")
        self.registry = registry
        self.dedup = dedup
        self.workers = max(1, workers)
        self.processes = max(1, scheduling.processes)
        self.scheduling = scheduling
        self.stats = stats if stats is not None else RunStats()
        self.parallel = self.workers > 1 or self.processes > 1
        self._memo: dict[Key, Outcome] = {}
        self._prefix: dict[int, tuple[Any, ...]] = {}
        self._lanes: dict[int, str] = {}
        self.dispatcher = dispatcher or self._dispatcher()

    def _dispatcher(self) -> Dispatcher:
        size = max(self.workers, self.processes)
        executor: Executor
        batch = {}
        if self.processes > 1:
            factory = self.scheduling.factory or RegistryFactory()
            executor = RoutedExecutor(
                ThreadExecutor(self.registry, size),
                ProcessExecutor(self.processes, factory, self.scheduling.start_method),
            )
            batch = {CPU: PROCESS_BATCH}
        elif self.workers > 1:
            executor = ThreadExecutor(self.registry, self.workers)
        else:
            executor = InlineExecutor(self.registry)
        limits = lane_limits(size, self.scheduling.network_limit)
        lanes = {
            CPU: Lane(CPU, limits[CPU] * 4, breaker=False),
            NETWORK: Lane(NETWORK, limits[NETWORK]),
        }
        return Dispatcher(
            executor,
            lanes,
            self.scheduling.retry,
            self.stats,
            batch=batch,
            in_flight=size * 4 * max(batch.values(), default=1) * 2,
        )

    def close(self) -> None:
        self.dispatcher.close()

    def _lane(self, item: Binding) -> str:
        found = self._lanes.get(id(item))
        if found is None:
            overrides = self.scheduling.lane_overrides
            found = overrides.get(item.info.label) or overrides.get(item.info.guid)
            if found is None:
                found = NETWORK if item.info.providers and not self.scheduling.local else CPU
            self._lanes[id(item)] = found
        return found

    def _key(self, item: Binding, data: Values, number: int) -> Key:
        prefix = self._prefix.get(id(item))
        if prefix is None:
            prefix = (item.info.guid, tuple(sorted(item.parameters.items())), item.input_terms)
            self._prefix[id(item)] = prefix
        values = tuple(data.get(term) for term in prefix[2])
        return (prefix[0], prefix[1], values, None if self.dedup else number)

    def _unit(self, key: Key, item: Binding, data: Values) -> Unit:
        values = {term: data.get(term) for term in item.input_terms}
        return Unit(key, key[0], key[1], values, self._lane(item))

    def call(self, item: Binding, data: Values, number: int) -> Outcome:
        found = self._memo.get(self._key(item, data, number))
        if found is not None:
            self.stats.memo_hits += 1
            return found
        return self._miss(item, data, number)

    def _miss(self, item: Binding, data: Values, number: int) -> Outcome:
        key = self._key(item, data, number)
        unit = self._unit(key, item, data)
        if not self.parallel and unit.lane == CPU:  # nothing to schedule, retry or throttle
            self.stats.calls += 1
            self.stats.calls_by_lane[CPU] += 1
            found = self._memo[key] = call_unit(self.registry, unit)[0]
        else:
            found = self._memo[key] = self.dispatcher.run([unit])[key]
        return found

    def prepare(
        self,
        batch: Sequence[Record],
        checks: Sequence[Binding | Unable],
        amendments: Sequence[Binding | Unable],
    ) -> None:
        """Run, through the dispatcher, the Test calls that processing ``batch`` will ask for."""
        if len(self._memo) > MAX_MEMO or not self.dedup:
            self._memo.clear()
        if not self.parallel:
            return
        runnable = [c for c in checks if isinstance(c, Binding)]
        self._fill(runnable, [(r.number, r.values) for r in batch])
        steps = [a for a in amendments if isinstance(a, Binding)]
        if not steps:
            return
        working = {r.number: dict(r.values) for r in batch}
        changed_by: dict[int, dict[str, tuple[str, str]]] = {n: {} for n in working}
        touched: set[int] = set()
        for step in steps:
            self._fill([step], list(working.items()))
            for number, data in working.items():
                response = self._peek(step, data, number)
                if (
                    isinstance(response, DQResponse)
                    and response.status in AMENDED_STATUSES
                    and isinstance(response.result, dict)
                ):
                    changes = apply_proposal(
                        number, step.label, response.result, data, changed_by[number]
                    )
                    if any(c.applied for c in changes):
                        touched.add(number)
        self._fill(runnable, [(n, working[n]) for n in sorted(touched)])

    def _peek(self, item: Binding, data: Values, number: int) -> Outcome:
        """The memoized outcome, running it if the fill did not (an abandoned run, say)."""
        found = self._memo.get(self._key(item, data, number))
        return found if found is not None else self._miss(item, data, number)

    def _fill(self, items: Sequence[Binding], records: Sequence[tuple[int, Values]]) -> None:
        """Run the missing distinct tuples, dispatching the Tests' groups round-robin."""
        queues: list[list[Unit]] = []
        for item in items:
            wanted: dict[Key, Unit] = {}
            for number, data in records:
                key = self._key(item, data, number)
                if key not in self._memo and key not in wanted:
                    wanted[key] = self._unit(key, item, data)
            queues.append(list(wanted.values()))
        order = list(round_robin(queues))
        self._memo.update(self.dispatcher.run(order))


def round_robin(queues: Iterable[Iterable[Any]]) -> Iterator[Any]:
    """Interleave the queues, one from each in turn (the dispatch order of ``_fill``)."""
    for row in zip_longest(*queues):
        yield from (t for t in row if t is not None)
