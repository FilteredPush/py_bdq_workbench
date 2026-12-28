"""The progress-listener interface, cancellation and the facade's error type."""

import threading

from ..model import FilterSummary
from ..run import RunStats


class WorkbenchError(ValueError):
    """A request the facade cannot carry out; the message says what is wrong with it."""


class RunCancelled(Exception):
    """Raised by ``CancellationToken.check`` after cancellation was requested."""


class CancellationToken:
    """A flag a caller sets, from any thread, to stop a run at its next safe point.

    Runs check it between chunks of records (and between records in the per-record
    debugging run); work already handed to a chunk finishes first.
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise RunCancelled()


class ProgressListener:
    """What a run reports. Every method does nothing here; override what you need.

    Methods are called on the thread that runs the work, so a GUI forwards them to its
    own thread. ``phase`` is one of ``open``, ``filter``, ``preflight``, ``run``,
    ``report``.
    """

    def phase_started(self, phase: str, total: int | None = None) -> None:
        """A phase began; ``total`` is the number of records when it is known."""

    def phase_finished(self, phase: str) -> None:
        """A phase ended (also when the run was cancelled in it)."""

    def records_done(self, records: int, stats: RunStats) -> None:
        """Another chunk of records is complete; ``records`` is the number done so far."""

    def filtered(self, summary: FilterSummary) -> None:
        """The record filters were applied; ``summary`` has the counts."""

    def note(self, text: str) -> None:
        """Something the user should know about the input."""

    def warning(self, text: str) -> None:
        """Something that may make the results less useful than expected."""

    def finished(self, cancelled: bool, stats: RunStats) -> None:
        """The run ended, completed or cancelled."""


class RecordingListener(ProgressListener):
    """A listener that keeps what it is told, for tests and for a GUI log."""

    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []
        self.notes: list[str] = []
        self.warnings: list[str] = []
        self.records = 0
        self.cancelled: bool | None = None

    def phase_started(self, phase: str, total: int | None = None) -> None:
        self.events.append(("start", (phase, total)))

    def phase_finished(self, phase: str) -> None:
        self.events.append(("end", phase))

    def records_done(self, records: int, stats: RunStats) -> None:
        self.records = records
        self.events.append(("records", records))

    def filtered(self, summary: FilterSummary) -> None:
        self.events.append(("filtered", (summary.kept, summary.total)))

    def note(self, text: str) -> None:
        self.notes.append(text)

    def warning(self, text: str) -> None:
        self.warnings.append(text)

    def finished(self, cancelled: bool, stats: RunStats) -> None:
        self.cancelled = cancelled
