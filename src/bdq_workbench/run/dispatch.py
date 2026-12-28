"""Executing Test calls: units of work, executors (inline, threads, processes) and the dispatcher.

A ``Unit`` is one Test call as plain data (the Test's GUID, its Parameters and the values
of the terms it declares), so it can cross a process boundary. Process workers build
their own registry and provider context once, from a picklable ``RegistryFactory``;
no live client, cache or registry is ever pickled, and provider caches are therefore
per process and last for the run only.

The ``Dispatcher`` runs a list of units through the resource lanes (``resilience.py``)
on an executor. It starts work only when its lane has room, retries a call whose
provider failed after a backoff held on a timer (no worker sleeps), and records every
unit's outcome by key. Which worker ran a unit never affects its outcome.
"""

import heapq
import random
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from dataclasses import dataclass
from multiprocessing import get_context
from typing import Any, Protocol

from bdq_qc.ffdq import (
    ConfigurationError,
    Context,
    DQResponse,
    Registry,
    ResultState,
    ServiceUnavailable,
    discover,
)
from bdq_qc.providers import replay_context, standard_context

from .resilience import (
    CPU,
    NETWORK,
    Lane,
    ObservingContext,
    RetryPolicy,
    RunStats,
    ServiceWatch,
    observe_context,
)

Values = Mapping[str, str | None]
Key = tuple[Any, ...]


@dataclass(frozen=True)
class Failure:
    """A Test that raised or returned a non-Response; ``why`` becomes the ERROR comment."""

    why: str


Outcome = DQResponse[Any] | Failure
Result = tuple[Outcome, bool]  # the outcome, and whether a provider reported a service failure


@dataclass(frozen=True)
class Unit:
    key: Key
    guid: str
    parameters: tuple[tuple[str, str], ...]
    values: Values
    lane: str = CPU


def build_context(
    replay: Sequence[str], live: Sequence[str], options: Mapping[str, Any] | None = None
) -> Context:
    """The provider context of a run.

    With no ``replay``, ``live`` or ``options`` (a normal run) nothing is chosen here: the
    result is the unbound context, so each Test resolves its own source authority and the
    library's process-local cached live provider, lazily, observed for service failures.
    ``replay`` (strict, from recorded files, never the network), ``live`` and ``options``
    (such as a fake ``transport``) are development overrides that build a strict bound
    context. Construction does no network I/O.
    """
    if not replay and not live and not options:
        return ObservingContext()
    if replay:
        fixtures: dict[str, str] = {}
        for item in replay:
            name, separator, path = item.partition("=")
            if not separator or not name or not path:
                raise ValueError(f"--replay expects NAME=FILE, not {item!r}")
            fixtures[name] = path
        try:
            context = replay_context(fixtures)
        except (OSError, ValueError, KeyError) as error:
            raise ConfigurationError(f"cannot read a --replay fixture: {error}") from error
        if live:
            context = standard_context(live, extra=context.providers, **(options or {}))
        return context
    return standard_context(live or None, **(options or {}))


@dataclass(frozen=True)
class RegistryFactory:
    """Builds the bound registry of a worker; picklable, so it works under ``spawn``."""

    replay: tuple[str, ...] = ()
    live: tuple[str, ...] = ()
    options: tuple[tuple[str, Any], ...] = ()

    def __call__(self) -> Registry:
        context = build_context(self.replay, self.live, dict(self.options))
        return discover().bind(observe_context(context))


def call_unit(registry: Registry, unit: Unit) -> Result:
    """Run one SingleRecord Test; a Test must not abort the run."""
    ServiceWatch.reset()
    try:
        response = registry.run_test(unit.guid, unit.values, dict(unit.parameters))
        if not isinstance(response, DQResponse):
            raise TypeError(f"returned {type(response).__name__}, not a DQResponse")
    except Exception as error:
        failure = Failure(f"{type(error).__name__}: {error}")
        return failure, ServiceWatch.failed() or isinstance(error, ServiceUnavailable)
    return response, ServiceWatch.failed()


_worker_registry: Registry | None = None


def _init_worker(factory: Callable[[], Registry]) -> None:
    global _worker_registry
    _worker_registry = factory()


def _run_in_worker(units: list[Unit]) -> list[Result]:
    assert _worker_registry is not None
    return [call_unit(_worker_registry, u) for u in units]


class Executor(Protocol):
    def submit(self, units: list[Unit]) -> "Future[list[Result]]": ...

    def close(self) -> None: ...


class InlineExecutor:
    """Runs each batch in the caller's thread, on the caller's registry."""

    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def submit(self, units: list[Unit]) -> "Future[list[Result]]":
        future: Future[list[Result]] = Future()
        future.set_result([call_unit(self.registry, u) for u in units])
        return future

    def close(self) -> None:
        pass


class ThreadExecutor:
    def __init__(self, registry: Registry, workers: int) -> None:
        self.registry = registry
        self.pool = ThreadPoolExecutor(workers)

    def submit(self, units: list[Unit]) -> "Future[list[Result]]":
        return self.pool.submit(lambda: [call_unit(self.registry, u) for u in units])

    def close(self) -> None:
        self.pool.shutdown(wait=True, cancel_futures=True)


class ProcessExecutor:
    """Worker processes, each with its own registry and provider context."""

    def __init__(
        self, processes: int, factory: Callable[[], Registry], start_method: str | None = None
    ) -> None:
        self.pool = ProcessPoolExecutor(
            processes,
            mp_context=get_context(start_method) if start_method else None,
            initializer=_init_worker,
            initargs=(factory,),
        )

    def submit(self, units: list[Unit]) -> "Future[list[Result]]":
        return self.pool.submit(_run_in_worker, units)

    def close(self) -> None:
        self.pool.shutdown(wait=True, cancel_futures=True)


class RoutedExecutor:
    """Network-lane batches run on threads in this process, the rest on worker processes.

    A provider (its cache and its request spacing, such as ChecklistBank's one request a
    second) is process-local. Keeping the Tests that consult one in the main process gives
    the run a single cache and a single throttle, not N of each.
    """

    def __init__(self, network: Executor, cpu: Executor) -> None:
        self.network, self.cpu = network, cpu

    def submit(self, units: list[Unit]) -> "Future[list[Result]]":
        return (self.network if units[0].lane == NETWORK else self.cpu).submit(units)

    def close(self) -> None:
        self.network.close()
        self.cpu.close()


def abandoned_response(lane: str) -> DQResponse[Any]:
    return DQResponse(
        ResultState.EXTERNAL_PREREQUISITES_NOT_MET,
        None,
        f"Not run: the {lane} lane was abandoned after repeated service failures",
    )


class Dispatcher:
    """Runs units through the lanes on an executor, with throttling, breaker and retries."""

    def __init__(
        self,
        executor: Executor,
        lanes: Mapping[str, Lane],
        policy: RetryPolicy,
        stats: RunStats,
        *,
        batch: Mapping[str, int] | None = None,
        in_flight: int = 64,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        seed: int = 0,
    ) -> None:
        self.executor = executor
        self.lanes = dict(lanes)
        self.policy = policy
        self.stats = stats
        self.batch = {CPU: 1, NETWORK: 1, **(batch or {})}
        self.in_flight = max(1, in_flight)
        self.clock = clock
        self.sleep = sleep
        self.random = random.Random(seed)  # jitter only; never affects an outcome

    def run(self, units: Sequence[Unit]) -> dict[Key, Outcome]:
        out: dict[Key, Outcome] = {}
        queues: dict[str, deque[tuple[Unit, int]]] = {n: deque() for n in self.lanes}
        for unit in units:
            queues[unit.lane].append((unit, 1))
        retries: list[tuple[float, int, Unit, int]] = []
        flying: dict[Future[list[Result]], list[tuple[Unit, int]]] = {}
        serial = 0
        while True:
            now = self.clock()
            while retries and retries[0][0] <= now:
                _, _, unit, attempt = heapq.heappop(retries)
                queues[unit.lane].appendleft((unit, attempt))
            self._abandon(queues, out)
            self._start(queues, flying, now)
            if not (any(queues.values()) or retries or flying):
                return out
            wake = self._wake(queues, retries)
            timeout = None if wake is None else max(0.0, wake - now)
            if not flying:
                if timeout is None:
                    raise RuntimeError("the scheduler has queued work it cannot start")
                self.sleep(timeout)
                continue
            done, _ = wait(flying, timeout=timeout, return_when=FIRST_COMPLETED)
            for future in done:
                items = flying.pop(future)
                for (unit, attempt), (outcome, failed) in zip(items, future.result(), strict=True):
                    retry = self._finish(unit, attempt, outcome, failed, out)
                    if retry is not None:
                        serial += 1
                        heapq.heappush(retries, (retry, serial, unit, attempt + 1))

    def _finish(
        self, unit: Unit, attempt: int, outcome: Outcome, failed: bool, out: dict[Key, Outcome]
    ) -> float | None:
        """Account for one finished call; the time a retry is due, or None when final."""
        lane = self.lanes[unit.lane]
        self.stats.calls += 1
        self.stats.calls_by_lane[lane.name] += 1
        if not failed or lane.name == CPU:
            if lane.name == CPU:
                lane.neutral()
            else:
                lane.succeeded()
            out[unit.key] = outcome
            return None
        self.stats.service_failures += 1
        before, opens, was_abandoned = lane.limit, lane.opens, lane.abandoned
        lane.failed(self.clock())
        if lane.limit < before:
            self.stats.throttled[lane.name] += 1
        if lane.opens > opens:
            self.stats.opened[lane.name] += 1
        if lane.abandoned and not was_abandoned:
            self.stats.abandoned_lanes.append(lane.name)
        if attempt >= self.policy.attempts:
            out[unit.key] = outcome
            return None
        self.stats.retries += 1
        return self.clock() + self.policy.delay(attempt, self.random.random())

    def _abandon(
        self, queues: Mapping[str, deque[tuple[Unit, int]]], out: dict[Key, Outcome]
    ) -> None:
        for name, lane in self.lanes.items():
            if lane.abandoned:
                response = abandoned_response(name)
                while queues[name]:
                    unit, _ = queues[name].popleft()
                    out[unit.key] = response
                    self.stats.abandoned += 1

    def _start(
        self,
        queues: Mapping[str, deque[tuple[Unit, int]]],
        flying: dict[Future[list[Result]], list[tuple[Unit, int]]],
        now: float,
    ) -> None:
        """Start batches while some lane has both queued work and room, taking turns."""
        progress = True
        while progress:
            progress = False
            for name, lane in self.lanes.items():
                queue = queues[name]
                free = self.in_flight - sum(len(i) for i in flying.values())
                size = min(self.batch[name], lane.room(now), len(queue), free)
                if size < 1:
                    continue
                items = [queue.popleft() for _ in range(size)]
                lane.started(size)
                flying[self.executor.submit([u for u, _ in items])] = items
                progress = True

    def _wake(
        self,
        queues: Mapping[str, deque[tuple[Unit, int]]],
        retries: Sequence[tuple[float, int, Unit, int]],
    ) -> float | None:
        times = [retries[0][0]] if retries else []
        for name, lane in self.lanes.items():
            at = lane.wake_at()
            if at is not None and queues[name]:
                times.append(at)
        return min(times) if times else None

    def close(self) -> None:
        self.executor.close()
