"""Distinct-tuple deduplication and the thread scheduler.

A SingleRecord Test reads only the terms it declares and its Parameters, so two
records with the same values for those terms get the same Response. ``Runner``
remembers the outcome per (Test, Parameters, input tuple), exact string equality
with no normalization, and a Test runs once per distinct tuple however many
records share it, in every phase: the PRE Responses of records an Amendment did
not touch are the POST Responses by the same key.

With several workers a chunk of records is *prepared* first: the Tests the
record loop will ask for are run on a thread pool, the distinct tuples of the
Tests dispatched round-robin so that no Test fills the pool. Preparing only fills
the memo; the record loop that builds the Responses is the same code as the
serial run and reads the memo (running anything missing inline), so the output
order depends only on record and Test order, never on scheduling, and a wrong
guess at what to prepare costs time, not correctness. Counting Measures are
cheap and depend on one record's Responses; they are never deduplicated.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import zip_longest
from typing import Any

from bdq_qc.ffdq import DQResponse, Registry

from ..model import Record
from .binding import Binding, Unable
from .phases import AMENDED_STATUSES, apply_proposal

DEFAULT_CHUNK = 2000
MAX_MEMO = 500_000  # entries; the memo is emptied between chunks when it has grown past this

Values = Mapping[str, str | None]


@dataclass(frozen=True)
class Failure:
    """A Test that raised or returned a non-Response; ``why`` becomes the ERROR comment."""

    why: str


Outcome = DQResponse[Any] | Failure
Call = Callable[[Binding, Values, int], Outcome]


def invoke_test(registry: Registry, item: Binding, data: Values) -> Outcome:
    """Run one SingleRecord Test; a Test must not abort the run."""
    try:
        response = registry.run_test(item.info.guid, data, item.parameters)
        if not isinstance(response, DQResponse):
            raise TypeError(f"returned {type(response).__name__}, not a DQResponse")
    except Exception as error:
        return Failure(f"{type(error).__name__}: {error}")
    return response


class Runner:
    """Memoizing, optionally parallel, Test calls with the signature of ``Call``."""

    def __init__(self, registry: Registry, dedup: bool = True, workers: int = 1) -> None:
        self.registry = registry
        self.dedup = dedup
        self.workers = max(1, workers)
        self._memo: dict[tuple[Any, ...], Outcome] = {}
        self._prefix: dict[int, tuple[Any, ...]] = {}
        self._pool = ThreadPoolExecutor(self.workers) if self.workers > 1 else None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)

    def _key(self, item: Binding, data: Values, number: int) -> tuple[Any, ...]:
        prefix = self._prefix.get(id(item))
        if prefix is None:
            prefix = (item.info.guid, tuple(sorted(item.parameters.items())), item.input_terms)
            self._prefix[id(item)] = prefix
        values = tuple(data.get(term) for term in prefix[2])
        return (prefix[0], prefix[1], values, None if self.dedup else number)

    def call(self, item: Binding, data: Values, number: int) -> Outcome:
        key = self._key(item, data, number)
        found = self._memo.get(key)
        if found is None:
            found = self._memo[key] = invoke_test(self.registry, item, data)
        return found

    def prepare(
        self,
        batch: Sequence[Record],
        checks: Sequence[Binding | Unable],
        amendments: Sequence[Binding | Unable],
    ) -> None:
        """Run, on the pool, the Test calls that processing ``batch`` will ask for."""
        if len(self._memo) > MAX_MEMO or not self.dedup:
            self._memo.clear()
        if self._pool is None:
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
                response = self.call(step, data, number)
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

    def _fill(self, items: Sequence[Binding], records: Sequence[tuple[int, Values]]) -> None:
        """Run the missing distinct tuples, dispatching the Tests' groups round-robin."""
        assert self._pool is not None
        queues: list[list[tuple[tuple[Any, ...], Binding, Values]]] = []
        for item in items:
            wanted: dict[tuple[Any, ...], tuple[Binding, Values]] = {}
            for number, data in records:
                key = self._key(item, data, number)
                if key not in self._memo and key not in wanted:
                    wanted[key] = (item, data)
            queues.append([(key, b, dict(d)) for key, (b, d) in wanted.items()])
        order = list(round_robin(queues))
        outcomes = self._pool.map(lambda t: invoke_test(self.registry, t[1], t[2]), order)
        for (key, _, _), outcome in zip(order, outcomes, strict=True):
            self._memo[key] = outcome


def round_robin(queues: Iterable[Iterable[Any]]) -> Iterator[Any]:
    """Interleave the queues, one from each in turn (the dispatch order of ``_fill``)."""
    for row in zip_longest(*queues):
        yield from (t for t in row if t is not None)
