"""The record pipeline: Tests, counting Measures, response lines and tallies for chunks of records.

``execute`` (``execute.py``) builds one ``RecordResponse`` object per Response and the CLI then
serializes and tabulates each, which costs several milliseconds per record at 100 Responses
per record. This module does the same work, with the same output byte for byte, on a chunk
of records at a time and without per-Response objects:

* a Test's outcome is *cooked* once per distinct input tuple (status, result, comment, the
  JSON text of that tail, and a small integer naming its state), so a record's Responses
  are the cooked outcomes of the tuples it has;
* the JSON line of a Response is the record's head (``record``, ``file``, ``line``), the
  Test's fixed middle (``label`` to ``phase``) and the cooked tail, joined;
* the counting Measures of a record depend only on the states of its Responses, so they
  are computed once per distinct vector of states;
* the summary is tallied per (Test, phase, outcome) and merged, and the typed Responses
  that MultiRecord Measures aggregate are counted per distinct state, never kept.

A chunk's ``ChunkOutput`` is all the main process needs: text to write, a ``SummaryPart``
to merge and Measure inputs to add. Chunks are independent, so worker processes can each
run a ``ChunkPipeline`` on chunks and the main process assembles the outputs in chunk order.
What is written depends only on record order and Test order.
"""

import csv
import io
import json
from collections import Counter, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from multiprocessing import get_context
from typing import Any

from bdq_qc.ffdq import (
    DQResponse,
    Registry,
    ResponseCollectionError,
    SourcedResponse,
    is_empty,
)

from ..model import Dataset, Record, SourceRef, describe_record
from .binding import Binding, Unable
from .dispatch import Failure, Outcome, RegistryFactory
from .execute import ERROR, UNABLE_TO_RUN, _counted_kind, counting_items, split_items
from .output import change_line
from .phases import (
    AMENDED_STATUSES,
    AMENDMENT,
    POST_AMENDMENT,
    PRE_AMENDMENT,
    Change,
    apply_proposal,
)
from .resilience import CPU, NETWORK, RunStats
from .schedule import MAX_MEMO, Runner, Scheduling
from .summary import ATTENTION_CAP, ATTENTION_RESULTS, Attention, SummaryPart, summary_key

PHASES = (PRE_AMENDMENT, AMENDMENT, POST_AMENDMENT)
PRE, AMEND, POST = 0, 1, 2
DEFAULT_PIPELINE_CHUNK = 500
MAX_COUNTING = 100_000  # distinct state vectors remembered for the counting Measures

__all__ = ["ChunkOutput", "ChunkPipeline", "PipelineOptions", "local_cpu", "stream"]


@dataclass(frozen=True)
class PipelineOptions:
    """What a pipeline produces besides the response lines."""

    measure_phase: str = PRE_AMENDMENT
    streamed: frozenset[str] = frozenset()  # aggregated Test GUIDs: count their typed Responses
    whole: frozenset[str] = frozenset()  # aggregated Test GUIDs: keep every typed Response
    dedup: bool = True
    amended_terms: tuple[str, ...] | None = None  # write the final values of these terms
    changes: bool = False
    chunk: int = DEFAULT_PIPELINE_CHUNK


@dataclass
class ChunkOutput:
    """The result of one chunk of records, to be applied in chunk order."""

    text: str = ""
    changes: str = ""
    amended: str = ""
    summary: SummaryPart = field(default_factory=SummaryPart)
    measures: list[tuple[str, DQResponse[Any], int]] = field(default_factory=list)
    whole: list[tuple[str, int, DQResponse[Any]]] = field(default_factory=list)
    records: int = 0
    calls: int = 0  # Test calls made here; the scheduler counts its own
    memo_hits: int = 0


class Cooked:
    """A Test's outcome prepared for output; one per distinct outcome, shared by its records."""

    __slots__ = (
        "status",
        "result",
        "comment",
        "typed",
        "tail",
        "state",
        "key",
        "count_key",
        "attention",
        "proposal",
    )

    def __init__(
        self,
        status: str,
        result: Any,
        comment: str,
        typed: DQResponse[Any] | None,
        state: int,
    ) -> None:
        self.status = status
        self.result = result
        self.comment = comment
        self.typed = typed
        self.state = state if typed is not None else -1  # -1: nothing to count
        self.tail = (
            json.dumps(
                {"status": status, "result": result, "comment": comment}, ensure_ascii=False
            )[1:-1]
            + "}"
        )
        self.key = summary_key(False, status, result)
        self.count_key = summary_key(True, status, result)
        self.attention = result in ATTENTION_RESULTS
        self.proposal = result if status in AMENDED_STATUSES and isinstance(result, dict) else None


def _plain(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


class Cooker:
    """Makes ``Cooked`` outcomes and names their states; the states are small integers."""

    def __init__(self) -> None:
        self._states: dict[Any, int] = {}
        self._failures: dict[str, Cooked] = {}
        self._outcomes: dict[int, tuple[Outcome, Cooked]] = {}

    def state(self, status: str, result: Any) -> int:
        try:
            key = (status, result)
            hash(key)
        except TypeError:
            key = (status, json.dumps(result, sort_keys=True, ensure_ascii=False))
        return self._states.setdefault(key, len(self._states))

    def response(self, response: DQResponse[Any]) -> Cooked:
        status, result = _plain(response.status), _plain(response.result)
        return Cooked(status, result, response.comment, response, self.state(status, result))

    def failure(self, why: str, status: str = ERROR) -> Cooked:
        found = self._failures.get(why + status)
        if found is None:
            found = self._failures[why + status] = Cooked(status, None, why, None, -1)
        return found

    def outcome(self, outcome: Outcome) -> Cooked:
        """The cooked form of a dispatcher outcome, remembered for the outcome object."""
        if isinstance(outcome, Failure):
            return self.failure(outcome.why)
        found = self._outcomes.get(id(outcome))
        if found is None:
            if len(self._outcomes) > MAX_MEMO:
                self._outcomes.clear()
            found = self._outcomes[id(outcome)] = (outcome, self.response(outcome))
        return found[1]


class FastTest:
    """Calls one registered Test the way ``Registry.run_test`` does, without re-deriving its info.

    ``run_test`` inspects the Test's signature on every call. The inputs and Parameters of
    a bound Test never change, so the keyword arguments are worked out once. A Test the
    shortcut does not cover (an unknown Parameter) goes through ``run_test``.
    """

    def __init__(self, registry: Registry, binding: Binding) -> None:
        info = binding.info
        given = dict(binding.parameters)
        self.registry, self.guid, self.given = registry, info.guid, given
        self.function = registry.lookup(info.guid)
        self.fixed: dict[str, str] = {}
        self.reads: list[tuple[str, str]] = []
        for argument in info.arguments:
            if argument.role == "Parameter":
                value = given.get(argument.term)
                if value is not None and not is_empty(value):
                    self.fixed[argument.name] = value
            else:
                self.reads.append((argument.name, argument.term))
        self.slow = bool(set(given) - set(info.terms("Parameter")))

    def __call__(self, values: Mapping[str, str | None]) -> Any:
        if self.slow:
            return self.registry.run_test(self.guid, values, self.given)
        kwargs = {name: values.get(term) for name, term in self.reads}
        kwargs.update(self.fixed)
        return self.function(**kwargs)


def _mid(label: str, guid: str, version: str, kind: str, phase: str) -> str:
    fixed = {"label": label, "guid": guid, "version": version, "kind": kind, "phase": phase}
    return json.dumps(fixed, ensure_ascii=False)[1:-1] + ", "


class Step:
    """One selected item: where its Responses go and how it is called."""

    __slots__ = (
        "slot",
        "label",
        "guid",
        "kind",
        "item",
        "terms",
        "fast",
        "memo",
        "mids",
        "unable",
        "counting",
        "argument",
        "function",
    )

    def __init__(self, slot: int, item: Binding | Unable, registry: Registry, cooker: Cooker):
        self.slot, self.item = slot, item
        self.memo: dict[tuple[str | None, ...], Cooked] = {}
        self.unable: Cooked | None = None
        self.fast: FastTest | None = None
        self.argument: str | None = None
        self.function: Callable[..., Any] | None = None
        self.counting = False
        if isinstance(item, Unable):
            self.label, self.guid, version, self.kind = (
                item.label,
                item.guid,
                item.version,
                item.kind,
            )
            self.terms: tuple[str, ...] = ()
            self.unable = cooker.failure(item.reason, UNABLE_TO_RUN)
        else:
            info = item.info
            self.label, self.guid, version, self.kind = (
                info.label,
                info.guid,
                info.version,
                info.kind,
            )
            self.terms = item.input_terms
        self.mids = tuple(_mid(self.label, self.guid, version, self.kind, p) for p in PHASES)

    def prepare(self, registry: Registry, counting: bool) -> None:
        item = self.item
        assert isinstance(item, Binding)
        if counting:
            self.counting = True
            self.argument = next(a.name for a in item.info.arguments if a.role == "ActedUpon")
            self.function = registry.lookup(item.info.guid)
        else:
            self.fast = FastTest(registry, item)


class ChunkPipeline:
    """Runs chunks of records through the selected items; see the module docstring.

    With a ``runner`` the Test calls go through it (threads, resource lanes, retries);
    without one they are made here, memoized per distinct input tuple when ``dedup``.
    """

    def __init__(
        self,
        items: Sequence[Binding | Unable],
        registry: Registry,
        options: PipelineOptions,
        runner: Runner | None = None,
    ) -> None:
        self.options = options
        self.runner = runner
        self.cooker = Cooker()
        checks, amendments, _ = split_items(items)
        counting = counting_items(items)
        self.steps: list[Step] = []

        def make(item: Binding | Unable, is_counting: bool = False) -> Step:
            step = Step(len(self.steps), item, registry, self.cooker)
            if isinstance(item, Binding):
                step.prepare(registry, is_counting)
            self.steps.append(step)
            return step

        self.checks = [make(i) for i in checks]
        self.amendments = [make(i) for i in amendments]
        self.counting = {
            kind: [make(c, True) for c in counting if _counted_kind(c) == kind]
            for kind in ("Validation", "Amendment")
        }
        self.counted = {
            "Validation": [i for i, s in enumerate(self.checks) if s.kind == "Validation"],
            "Amendment": list(range(len(self.amendments))),
        }
        self.streamed = [s for s in self.checks if s.guid in options.streamed]
        self.whole = [s for s in self.checks if s.guid in options.whole]
        self.steps_pre = [*self.checks, *self.counting["Validation"]]
        self.steps_pre_single = [*self.steps_pre, *self.counting["Amendment"]]
        self.steps_amend = [*self.amendments, *self.counting["Amendment"]]
        self._counted: dict[tuple[Any, ...], list[Cooked]] = {}
        self._files: dict[str, str] = {}
        self.calls = self.memo_hits = 0

    def call(self, step: Step, values: Mapping[str, str | None], number: int) -> Cooked:
        if step.unable is not None:
            return step.unable
        if self.runner is not None:
            assert isinstance(step.item, Binding)
            return self.cooker.outcome(self.runner.call(step.item, values, number))
        get = values.get
        key = tuple([get(term) for term in step.terms])
        if self.options.dedup:
            found = step.memo.get(key)
            if found is not None:
                self.memo_hits += 1
                return found
        assert step.fast is not None
        self.calls += 1
        try:
            response = step.fast(values)
            if not isinstance(response, DQResponse):
                raise TypeError(f"returned {type(response).__name__}, not a DQResponse")
            cooked = self.cooker.response(response)
        except Exception as error:  # a Test must not abort the run
            cooked = self.cooker.failure(f"{type(error).__name__}: {error}")
        if self.options.dedup:
            step.memo[key] = cooked
        return cooked

    def _count(self, kind: str, cooked: Sequence[Cooked], steps: Sequence[Step]) -> list[Cooked]:
        """The counting Measures of ``kind`` on the Responses ``cooked`` of ``steps``."""
        measures = self.counting[kind]
        if not measures:
            return []
        key = (kind, tuple([c.state for c in cooked]))
        found = self._counted.get(key)
        if found is None:
            sourced = [
                SourcedResponse(s.guid, c.typed, "0")
                for s, c in zip(steps, cooked, strict=True)
                if c.typed is not None
            ]
            found = []
            for measure in measures:
                assert measure.function is not None and measure.argument is not None
                try:
                    response = measure.function(**{measure.argument: sourced})
                    if not isinstance(response, DQResponse):
                        raise TypeError(f"returned {type(response).__name__}, not a DQResponse")
                except (ResponseCollectionError, TypeError) as error:  # a binding defect
                    found.append(self.cooker.failure(f"{type(error).__name__}: {error}"))
                else:
                    found.append(self.cooker.response(response))
            if len(self._counted) >= MAX_COUNTING:
                self._counted.clear()
            self._counted[key] = found
        return found

    def _head(self, number: int, source: SourceRef | None) -> str:
        if source is None:
            return f'{{"record": {number}, "file": null, "line": null, '
        file = self._files.get(source.file)
        if file is None:
            file = self._files[source.file] = json.dumps(source.file, ensure_ascii=False)
        return f'{{"record": {number}, "file": {file}, "line": {source.line}, '

    def process(self, records: Sequence[Record]) -> ChunkOutput:
        """Everything for these records, as ``execute`` and the CLI would produce it."""
        options = self.options
        out = ChunkOutput()
        part = out.summary
        lines: list[str] = []
        tally: dict[tuple[int, int, Cooked], int] = {}
        changes_lines: list[str] = []
        amended_buffer = io.StringIO() if options.amended_terms is not None else None
        amended = (
            csv.writer(amended_buffer, lineterminator="\n") if amended_buffer is not None else None
        )
        checks, amendments = self.checks, self.amendments
        val_steps = [checks[i] for i in self.counted["Validation"]]
        val_at = self.counted["Validation"]
        call, count = self.call, self._count
        measure_phase = PHASES.index(options.measure_phase)
        calls0, hits0 = self.calls, self.memo_hits

        def emit(
            head: str,
            steps: Sequence[Step],
            cooked: Sequence[Cooked],
            phase: int,
            labels: list[str] | None = None,
        ) -> None:
            for step, c in zip(steps, cooked, strict=True):
                lines.append(head + step.mids[phase] + c.tail)
                key = (step.slot, phase, c)
                tally[key] = tally.get(key, 0) + 1
                if labels is not None and c.attention:
                    labels.append(step.label)

        for record in records:
            number, values, source = record.number, record.values, record.source
            head = self._head(number, source)
            pre = [call(step, values, number) for step in checks]
            pre_all = [*pre, *count("Validation", [pre[i] for i in val_at], val_steps)]
            attention: list[str] = []
            if not amendments:
                pre_all += count("Amendment", [], [])
                emit(head, self.steps_pre_single, pre_all, PRE, attention)
                final = values
                changes: list[Change] = []
                post_all: list[Cooked] = []
            else:
                emit(head, self.steps_pre, pre_all, PRE, attention)
                working: dict[str, str | None] = dict(values)
                changed_by: dict[str, tuple[str, str]] = {}
                changes = []
                done: list[Cooked] = []
                for step in amendments:
                    c = call(step, working, number)
                    done.append(c)
                    if c.proposal is not None:
                        changes.extend(
                            apply_proposal(number, step.label, c.proposal, working, changed_by)
                        )
                emit(head, self.steps_amend, [*done, *count("Amendment", done, amendments)], AMEND)
                final = working
                if any(c.applied for c in changes):
                    post = [call(step, working, number) for step in checks]
                    post_all = [
                        *post,
                        *count("Validation", [post[i] for i in val_at], val_steps),
                    ]
                else:  # nothing changed, so the PRE Responses stand
                    post_all = pre_all
                emit(head, self.steps_pre, post_all, POST)
            if self.whole:
                chosen = pre_all if measure_phase == PRE else post_all
                for step in self.whole if chosen else ():
                    c = chosen[step.slot]
                    if c.typed is not None:
                        out.whole.append((step.guid, number, c.typed))
            applied = [c for c in changes if c.applied]
            part.amended_records += 1 if applied else 0
            part.changes_applied += len(applied)
            part.conflicts += len(changes) - len(applied)
            for change in applied:
                part.amended_by.setdefault(change.label, Counter())[change.term] += 1
            if attention:
                part.attention_total += 1
                if len(part.attention) < ATTENTION_CAP:
                    name = describe_record(Record(number, values, source))
                    part.attention.append(Attention(number, name, tuple(dict.fromkeys(attention))))
            if options.changes:
                changes_lines.extend(change_line(c) + "\n" for c in changes)
            if amended is not None:
                assert options.amended_terms is not None
                amended.writerow([final.get(t) or "" for t in options.amended_terms])
            part.records = number
        out.text = "\n".join(lines) + "\n" if lines else ""
        out.changes = "".join(changes_lines)
        out.amended = amended_buffer.getvalue() if amended_buffer is not None else ""
        part.responses = len(lines)
        slots = self.steps
        streamed = {s.slot for s in self.streamed}
        for (slot, phase, c), n in tally.items():
            step = slots[slot]
            key = c.count_key if step.counting else c.key
            tally_key = (step.label, PHASES[phase], c.status, key)
            part.tally[tally_key] = part.tally.get(tally_key, 0) + n
            if slot in streamed and phase == measure_phase and c.typed is not None:
                out.measures.append((step.guid, c.typed, n))
        out.records = len(records)
        out.calls = self.calls - calls0
        out.memo_hits = self.memo_hits - hits0
        if sum(len(s.memo) for s in self.checks + self.amendments) > MAX_MEMO:
            for s in self.steps:
                s.memo.clear()
        return out


def local_cpu(items: Sequence[Binding | Unable], scheduling: Scheduling) -> bool:
    """True when no Test of these items goes through the network lane.

    Then the Test calls need no scheduling, throttling or retries, and a worker can run
    whole records. Replayed fixtures (``scheduling.local``) are local, whatever the Test.
    """
    overrides = scheduling.lane_overrides
    for item in items:
        if not isinstance(item, Binding):
            continue
        lane = overrides.get(item.info.label) or overrides.get(item.info.guid)
        if lane is None:
            lane = NETWORK if item.info.providers and not scheduling.local else CPU
        if lane == NETWORK:
            return False
    return True


_worker: ChunkPipeline | None = None


def _init_worker(
    factory: Callable[[], Registry], items: Sequence[Binding | Unable], options: PipelineOptions
) -> None:
    global _worker
    _worker = ChunkPipeline(items, factory(), options)


def _work(records: list[Record]) -> ChunkOutput:
    assert _worker is not None
    return _worker.process(records)


def _chunks(dataset: Dataset, size: int) -> Iterator[list[Record]]:
    batch: list[Record] = []
    for record in dataset.records():
        batch.append(record)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def stream(
    dataset: Dataset,
    items: Sequence[Binding | Unable],
    registry: Registry,
    options: PipelineOptions,
    *,
    workers: int = 1,
    scheduling: Scheduling | None = None,
    stats: RunStats | None = None,
) -> Iterator[ChunkOutput]:
    """The outputs of the dataset's chunks in order; memory holds a few chunks, never the run.

    With ``scheduling.processes`` > 1 and no Test on the network lane, each worker process
    runs whole records (Tests, counting Measures, serialization) on its own registry and
    the chunks come back in order. Otherwise the records are processed here, with the
    scheduler (threads, lanes, retries) making the Test calls when it is needed.
    """
    scheduling = scheduling or Scheduling()
    stats = stats if stats is not None else RunStats()
    processes = max(1, scheduling.processes)
    if processes > 1 and local_cpu(items, scheduling):
        factory = scheduling.factory or RegistryFactory()
        context = get_context(scheduling.start_method) if scheduling.start_method else None
        pool = ProcessPoolExecutor(
            processes,
            mp_context=context,
            initializer=_init_worker,
            initargs=(factory, list(items), options),
        )
        try:
            flying: deque[Future[ChunkOutput]] = deque()
            for chunk in _chunks(dataset, options.chunk):
                flying.append(pool.submit(_work, chunk))
                if len(flying) >= processes * 3:
                    yield _account(flying.popleft().result(), stats)
            while flying:
                yield _account(flying.popleft().result(), stats)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        return
    parallel = workers > 1 or processes > 1
    needs_runner = parallel or not local_cpu(items, scheduling)
    runner = Runner(registry, options.dedup, workers, scheduling, stats) if needs_runner else None
    pipeline = ChunkPipeline(items, registry, options, runner)
    checks, amendments, _ = split_items(items)
    try:
        size = DEFAULT_PIPELINE_CHUNK if runner is None else max(options.chunk, 1)
        for batch in _chunks(dataset, size):
            if runner is not None:
                runner.prepare(batch, checks, amendments)
            result = pipeline.process(batch)
            if runner is None:
                _account(result, stats)
            else:
                stats.records += result.records
            yield result
    finally:
        if runner is not None:
            runner.close()


def _account(result: ChunkOutput, stats: RunStats) -> ChunkOutput:
    """Add what a pipeline counted to the run's statistics."""
    stats.records += result.records
    stats.calls += result.calls
    stats.calls_by_lane[CPU] += result.calls
    stats.memo_hits += result.memo_hits
    return result
