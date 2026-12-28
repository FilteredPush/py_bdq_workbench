"""Progress lines and end-of-run statistics on a text stream (standard error in the CLI)."""

import time
from collections.abc import Callable
from typing import TextIO

from .resilience import RunStats


class Progress:
    """Writes a line at most every ``interval`` seconds; ``finish`` writes the statistics."""

    def __init__(
        self,
        stats: RunStats,
        stream: TextIO,
        interval: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        enabled: bool = True,
    ) -> None:
        self.stats = stats
        self.stream = stream
        self.interval = interval
        self.clock = clock
        self.enabled = enabled
        self.start = self.last = clock()

    def tick(self) -> None:
        now = self.clock()
        if self.enabled and now - self.last >= self.interval:
            self.last = now
            elapsed = now - self.start
            rate = self.stats.records / elapsed if elapsed > 0 else 0.0
            self.stream.write(
                f"progress: {self.stats.records} records, {rate:.0f}/s, "
                f"{self.stats.calls} Test calls, {self.stats.retries} retries\n"
            )

    def finish(self) -> None:
        """The statistics when asked for, and always a notice of service trouble."""
        trouble = self.stats.service_failures or self.stats.abandoned_lanes
        if self.enabled or trouble:
            for line in self.stats.lines(self.clock() - self.start):
                self.stream.write(f"statistics: {line}\n")
