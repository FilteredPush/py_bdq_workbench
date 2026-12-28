"""Resource lanes, adaptive throttling, a circuit breaker, retries and run statistics.

A Test either needs no provider (lane ``cpu``) or consults a provider that may be a
remote service (lane ``network``). Each lane has a concurrency limit. On a service
failure the limit is halved; each success gives one back, up to the configured
maximum. After ``threshold`` consecutive failures the breaker opens: nothing is started
in the lane until a cooldown (doubling at each opening) has passed, then a single probe
runs; a success closes the breaker and a failure reopens it. A lane that has opened more
than ``max_opens`` times without a success in between is abandoned for the run: its
remaining work is answered ``EXTERNAL_PREREQUISITES_NOT_MET`` without invoking anything.

All of this is plain state with the time passed in, so it is tested with a fake clock.
What counts as a service failure is decided by ``ServiceWatch``: a provider
``fetch`` that raised ``ServiceUnavailable`` while a Test ran. A Test that returns
``EXTERNAL_PREREQUISITES_NOT_MET`` for another reason (a Parameter naming an unsupported
authority, say) is deterministic and is neither retried nor held against the lane.
"""

import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from bdq_qc.ffdq import Context, ServiceUnavailable

CPU = "cpu"
NETWORK = "network"
LANES = (CPU, NETWORK)

_seen = threading.local()


class ServiceWatch:
    """Per-thread record of whether a provider reported a service failure."""

    @staticmethod
    def reset() -> None:
        _seen.failed = False

    @staticmethod
    def failed() -> bool:
        return bool(getattr(_seen, "failed", False))

    @staticmethod
    def note() -> None:
        _seen.failed = True


class ObservedProvider:
    """A provider that tells ``ServiceWatch`` when ``fetch`` raised ``ServiceUnavailable``."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.authority = inner.authority
        self.dataset = inner.dataset

    def fetch(self, request: Any) -> Any:
        try:
            return self._inner.fetch(request)
        except ServiceUnavailable:
            ServiceWatch.note()
            raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def observe_context(context: Context) -> Context:
    """The context with every provider observed (idempotent); an unbound one already is."""
    if not context.bound:
        return context if isinstance(context, ObservingContext) else ObservingContext()
    return Context(
        {
            n: p if isinstance(p, ObservedProvider) else ObservedProvider(p)
            for n, p in context.providers.items()
        },
        context.bound,
    )


class ObservingContext(Context):
    """The unbound context, its library-resolved live providers observed.

    Tests choose their own source authority and resolve ``default_provider`` lazily in the
    process that runs them (never pickled, no network until a request is made); this only
    lets ``ServiceWatch`` see a service failure.
    """

    def __init__(self) -> None:
        super().__init__({}, bound=False)

    def provider(self, name: str) -> Any:
        return ObservedProvider(super().provider(name))


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with jitter for a Test call that failed on a service."""

    attempts: int = 3  # calls in all, so attempts - 1 retries
    base: float = 0.5
    cap: float = 10.0
    jitter: float = 0.25

    def delay(self, failures: int, unit_random: float) -> float:
        """Seconds to wait after the ``failures``-th failure; ``unit_random`` is in [0, 1)."""
        raw = min(self.cap, self.base * 2 ** max(0, failures - 1))
        return raw * (1 + self.jitter * (2 * unit_random - 1))


class Lane:
    """The concurrency limit and breaker of one resource lane."""

    def __init__(
        self,
        name: str,
        limit: int,
        *,
        breaker: bool = True,
        threshold: int = 5,
        cooldown: float = 1.0,
        max_cooldown: float = 60.0,
        max_opens: int = 6,
    ) -> None:
        self.name = name
        self.max_limit = max(1, limit)
        self.limit = self.max_limit
        self.in_flight = 0
        self.breaker = breaker
        self.threshold = threshold
        self.cooldown = cooldown
        self.max_cooldown = max_cooldown
        self.max_opens = max_opens
        self.state = "closed"  # closed, open, half-open
        self.consecutive = 0
        self.opens = 0
        self.reopen_at = 0.0
        self.abandoned = False

    def room(self, now: float) -> int:
        """How many more calls may start now."""
        if self.abandoned:
            return 0
        if self.state == "open":
            if now < self.reopen_at:
                return 0
            self.state = "half-open"
        if self.state == "half-open":
            return 1 if self.in_flight == 0 else 0
        return max(0, self.limit - self.in_flight)

    def wake_at(self) -> float | None:
        """When a held lane may start work again (None when not waiting on the clock)."""
        return self.reopen_at if self.state == "open" and not self.abandoned else None

    def started(self, count: int = 1) -> None:
        self.in_flight += count

    def succeeded(self) -> None:
        self.in_flight -= 1
        self.consecutive = 0
        self.opens = 0
        self.state = "closed"
        self.limit = min(self.max_limit, self.limit + 1)

    def failed(self, now: float) -> None:
        self.in_flight -= 1
        self.consecutive += 1
        self.limit = max(1, self.limit // 2)
        if not self.breaker or self.state == "open":
            return
        if self.state == "half-open" or self.consecutive >= self.threshold:
            self.opens += 1
            if self.opens > self.max_opens:
                self.abandoned = True
            self.state = "open"
            self.reopen_at = now + min(self.max_cooldown, self.cooldown * 2 ** (self.opens - 1))

    def neutral(self) -> None:
        """A call that ended without telling anything about the service."""
        self.in_flight -= 1


@dataclass
class RunStats:
    """Counters of a run, for the progress line and the end-of-run statistics."""

    records: int = 0
    calls: int = 0  # Test calls made, retries included
    memo_hits: int = 0
    retries: int = 0
    service_failures: int = 0
    abandoned: int = 0
    throttled: Counter[str] = field(default_factory=Counter)  # lane -> times its limit was halved
    opened: Counter[str] = field(default_factory=Counter)  # lane -> times its breaker opened
    abandoned_lanes: list[str] = field(default_factory=list)
    calls_by_lane: Counter[str] = field(default_factory=Counter)

    def lines(self, elapsed: float) -> list[str]:
        rate = self.records / elapsed if elapsed > 0 else 0.0
        lanes = ", ".join(f"{n} {c}" for n, c in sorted(self.calls_by_lane.items())) or "none"
        out = [
            f"{self.records} records in {elapsed:.1f} s ({rate:.0f}/s); "
            f"{self.calls} Test calls ({lanes}), {self.memo_hits} answered from the memo",
        ]
        if self.service_failures or self.retries or self.abandoned:
            out.append(
                f"{self.service_failures} service failures, {self.retries} retries, "
                f"{self.abandoned} calls not made because a lane was abandoned"
            )
        if self.throttled or self.opened:
            out.append(
                "lanes throttled "
                + (", ".join(f"{n} {c}x" for n, c in sorted(self.throttled.items())) or "never")
                + "; breaker opened "
                + (", ".join(f"{n} {c}x" for n, c in sorted(self.opened.items())) or "never")
            )
        if self.abandoned_lanes:
            out.append(f"abandoned lanes: {', '.join(self.abandoned_lanes)}")
        return out


def lane_limits(workers: int, network_limit: int | None) -> Mapping[str, int]:
    """Default concurrency per lane: every worker for cpu, ``network_limit`` for network."""
    return {CPU: max(1, workers), NETWORK: max(1, network_limit or workers)}
