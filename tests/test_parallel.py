"""W9: processes give the serial output; lanes, throttling, breaker and retries; fault injection."""

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import pytest
from bdq_qc.ffdq import (
    ActedUpon,
    ComplianceValue,
    ConfigurationError,
    Context,
    DQResponse,
    Registry,
    ResultState,
    ServiceUnavailable,
    validation,
)
from bdq_qc.ffdq.context import Request, Response

from bdq_workbench.ingest import read_delimited
from bdq_workbench.run import (
    CPU,
    NETWORK,
    Progress,
    RetryPolicy,
    RunStats,
    Scheduling,
    bind_test,
    execute,
    observe_context,
)
from bdq_workbench.run.dispatch import Dispatcher, InlineExecutor, Unit
from bdq_workbench.run.resilience import Lane
from bdq_workbench.terms import TermResolver
from conformance import EXTRACT, read_rows
from test_schedule import OUTPUTS, V, run_all

SERIAL = {"serial": ["--no-dedup"]}


@pytest.mark.parametrize(
    "extra", [["--start-method", "spawn"], ["--start-method", "fork", "--no-dedup"]]
)
def test_processes_write_the_serial_outputs_on_the_tg2_extract(tmp_path, extra):
    configs = SERIAL | {"processes": ["--processes", "2", *extra]}
    found = run_all(tmp_path, read_rows(EXTRACT), configs)
    assert set(found["serial"]) == set(OUTPUTS)
    assert found["processes"] == found["serial"]


class Clock:
    """A fake clock whose sleep advances it, so backoff and cooldown cost no time."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_retry_delay_doubles_to_a_cap_with_jitter_around_it():
    policy = RetryPolicy(attempts=5, base=1.0, cap=5.0, jitter=0.5)
    assert [policy.delay(n, 0.5) for n in (1, 2, 3, 4)] == [1.0, 2.0, 4.0, 5.0]
    assert policy.delay(1, 0.0) == 0.5
    assert policy.delay(1, 1.0) == 1.5


def test_lane_halves_on_failure_restores_on_success_and_never_drops_below_one():
    lane = Lane(NETWORK, 8, threshold=100)
    lane.started(4)
    lane.failed(0.0)
    lane.failed(0.0)
    assert lane.limit == 2
    lane.failed(0.0)
    lane.failed(0.0)
    assert lane.limit == 1
    lane.started(3)
    for _ in range(3):
        lane.succeeded()
    assert lane.limit == 4
    assert lane.room(0.0) == 4


def test_breaker_opens_waits_out_a_doubling_cooldown_probes_once_then_closes():
    lane = Lane(NETWORK, 4, threshold=2, cooldown=10.0, max_opens=3)
    lane.started(2)
    lane.failed(100.0)
    assert lane.state == "closed"
    lane.failed(100.0)
    assert (lane.state, lane.reopen_at) == ("open", 110.0)
    assert lane.room(109.0) == 0
    assert lane.room(110.0) == 1  # a single probe
    lane.started()
    assert lane.room(110.0) == 0
    lane.failed(110.0)  # the probe failed: reopen with twice the cooldown
    assert (lane.state, lane.reopen_at) == ("open", 130.0)
    assert lane.room(130.0) == 1
    lane.started()
    lane.succeeded()
    assert (lane.state, lane.opens, lane.abandoned) == ("closed", 0, False)


def test_lane_is_abandoned_after_too_many_openings_without_a_success():
    lane = Lane(NETWORK, 2, threshold=1, cooldown=1.0, max_opens=2)
    for step in range(3):
        assert lane.room(float(step * 100)) >= 1  # the cooldown has passed
        lane.started()
        lane.failed(float(step * 100))
    assert lane.abandoned
    assert lane.room(1e9) == 0


REMOTE = "00000000-0000-0000-0000-000000000021"
LOCAL = "00000000-0000-0000-0000-000000000022"
CONFIG = "00000000-0000-0000-0000-000000000023"
SOFT = "00000000-0000-0000-0000-000000000024"


class Flaky:
    """A provider that fails the first ``failures`` fetches of each value, or all of them."""

    authority, dataset = "flaky", "test"

    def __init__(self, failures: int | None = 2) -> None:
        self.failures = failures
        self.counts: dict[str, int] = {}
        self.lock = threading.Lock()

    def fetch(self, request: Request) -> Response:
        value = dict(request.params)["q"]
        with self.lock:
            self.counts[value] = self.counts.get(value, 0) + 1
            seen = self.counts[value]
        if self.failures is None or seen <= self.failures:
            raise ServiceUnavailable("down")
        return Response(200 if value == "Peru" else 404)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def fake_registry(provider: Flaky | None) -> Registry:
    """A remote Test using the provider, a local one, one that raises a configuration error
    and one that answers EXTERNAL_PREREQUISITES_NOT_MET for a reason other than a service."""
    registry = Registry()

    def factory(context: Context) -> Callable[..., DQResponse[ComplianceValue]]:
        @validation(
            label="VALIDATION_REMOTE_FAKE", guid=REMOTE, version=V.format(REMOTE), specification="s"
        )
        def remote(
            country: Annotated[str | None, ActedUpon("dwc:country")],
        ) -> DQResponse[ComplianceValue]:
            try:
                answer = context.provider("flaky").fetch(Request.of("u", {"q": country or ""}))
            except ServiceUnavailable:
                return DQResponse(ResultState.EXTERNAL_PREREQUISITES_NOT_MET, None, "down")
            state = (
                ComplianceValue.COMPLIANT if answer.status == 200 else ComplianceValue.NOT_COMPLIANT
            )
            return DQResponse(ResultState.RUN_HAS_RESULT, state)

        return remote

    registry.register_factory(factory, requires="flaky")

    @validation(
        label="VALIDATION_LOCAL_FAKE", guid=LOCAL, version=V.format(LOCAL), specification="s"
    )
    def local(
        country: Annotated[str | None, ActedUpon("dwc:country")],
    ) -> DQResponse[ComplianceValue]:
        return DQResponse(ResultState.RUN_HAS_RESULT, ComplianceValue.COMPLIANT)

    @validation(
        label="VALIDATION_CONFIG_FAKE", guid=CONFIG, version=V.format(CONFIG), specification="s"
    )
    def config(
        country: Annotated[str | None, ActedUpon("dwc:country")],
    ) -> DQResponse[ComplianceValue]:
        raise ConfigurationError("misconfigured")

    @validation(label="VALIDATION_SOFT_FAKE", guid=SOFT, version=V.format(SOFT), specification="s")
    def soft(
        country: Annotated[str | None, ActedUpon("dwc:country")],
    ) -> DQResponse[ComplianceValue]:
        return DQResponse(ResultState.EXTERNAL_PREREQUISITES_NOT_MET, None, "unsupported")

    registry.register(local)
    registry.register(config)
    registry.register(soft)
    return registry.bind(observe_context(Context({"flaky": provider} if provider else {})))


def units(registry: Registry, label: str, values: list[str], lane: str) -> list[Unit]:
    guid = registry.info(label).guid
    return [Unit((guid, v), guid, (), {"dwc:country": v}, lane) for v in values]


def dispatcher(registry: Registry, clock: Clock, policy: RetryPolicy, **lane: int) -> Dispatcher:
    lanes = {
        CPU: Lane(CPU, 4, breaker=False),
        NETWORK: Lane(NETWORK, 4, **{"threshold": 1000, **lane}),
    }
    return Dispatcher(
        InlineExecutor(registry), lanes, policy, RunStats(), clock=clock, sleep=clock.sleep
    )


def status(outcome) -> ResultState:
    assert isinstance(outcome, DQResponse)
    return outcome.status


def test_a_service_failure_is_retried_with_backoff_until_the_provider_answers():
    provider, clock = Flaky(failures=2), Clock()
    registry = fake_registry(provider)
    run = dispatcher(registry, clock, RetryPolicy(attempts=3, base=1.0, jitter=0.0))
    out = run.run(units(registry, "VALIDATION_REMOTE_FAKE", ["Peru", "Chile"], NETWORK))
    assert [status(o) for o in out.values()] == [ResultState.RUN_HAS_RESULT] * 2
    assert provider.total == 6
    assert (run.stats.retries, run.stats.service_failures) == (4, 4)
    assert clock.now == 3.0  # the 1 s and 2 s backoffs overlap for the two units


def test_attempts_run_out_and_the_last_response_stands():
    provider, clock = Flaky(failures=None), Clock()
    registry = fake_registry(provider)
    run = dispatcher(registry, clock, RetryPolicy(attempts=2, base=0.0))
    out = run.run(units(registry, "VALIDATION_REMOTE_FAKE", ["Peru"], NETWORK))
    assert status(next(iter(out.values()))) is ResultState.EXTERNAL_PREREQUISITES_NOT_MET
    assert provider.total == 2


def test_an_abandoned_lane_answers_the_rest_without_invoking_anything():
    provider, clock = Flaky(failures=None), Clock()
    registry = fake_registry(provider)
    run = dispatcher(
        registry, clock, RetryPolicy(attempts=1), threshold=1, cooldown=1.0, max_opens=1
    )
    values = [f"v{i}" for i in range(20)]
    out = run.run(units(registry, "VALIDATION_REMOTE_FAKE", values, NETWORK))
    assert len(out) == 20
    assert all(status(o) is ResultState.EXTERNAL_PREREQUISITES_NOT_MET for o in out.values())
    assert provider.total < 20  # the breaker stopped the calls
    assert run.stats.abandoned_lanes == [NETWORK]
    assert run.stats.abandoned == 20 - provider.total
    assert "abandoned" in str(out[(registry.info("VALIDATION_REMOTE_FAKE").guid, "v19")].comment)
    assert any("breaker opened" in line for line in run.stats.lines(1.0))


def test_neither_a_configuration_error_nor_an_unrelated_prerequisite_is_retried():
    clock = Clock()
    registry = fake_registry(Flaky(failures=0))
    run = dispatcher(registry, clock, RetryPolicy(attempts=5, base=1.0))
    work = units(registry, "VALIDATION_CONFIG_FAKE", ["x"], NETWORK)
    work += units(registry, "VALIDATION_SOFT_FAKE", ["x"], NETWORK)
    out = run.run(work)
    assert run.stats.retries == 0 and run.stats.calls == 2 and clock.now == 0.0
    assert "misconfigured" in out[(registry.info("VALIDATION_CONFIG_FAKE").guid, "x")].why


def dataset_of(tmp_path: Path, countries: list[str]):
    path = tmp_path / "fake.csv"
    path.write_text("dwc:country\n" + "".join(f"{c}\n" for c in countries), encoding="utf-8")
    return read_delimited(path, TermResolver())


@pytest.mark.parametrize("workers", [1, 4])
def test_flaky_provider_run_loses_no_record_and_equals_the_healthy_run(tmp_path, workers):
    countries = ["Peru", "Chile", "Peru", "Bolivia", "Chile"] * 8
    dataset = dataset_of(tmp_path, countries)
    scheduling = Scheduling(retry=RetryPolicy(attempts=3, base=0.0))

    def run(provider: Flaky) -> list:
        registry = fake_registry(provider)
        items = [bind_test(registry.info(label), dataset.terms) for label in registry.labels()]
        stats = RunStats()
        got = list(
            execute(dataset, items, registry, workers=workers, scheduling=scheduling, stats=stats)
        )
        return got

    healthy = run(Flaky(failures=0))
    flaky = run(Flaky(failures=2))
    assert len(flaky) == len(countries) * 4
    assert flaky == healthy


def test_a_dead_provider_becomes_a_response_for_every_record(tmp_path):
    dataset = dataset_of(tmp_path, ["Peru", "Chile", "Peru"] * 10)
    registry = fake_registry(Flaky(failures=None))
    items = [bind_test(registry.info(label), dataset.terms) for label in registry.labels()]
    got = list(
        execute(
            dataset,
            items,
            registry,
            workers=2,
            scheduling=Scheduling(retry=RetryPolicy(attempts=2, base=0.0)),
        )
    )
    remote = [r for r in got if r.label == "VALIDATION_REMOTE_FAKE"]
    assert len(remote) == 30
    assert {r.status for r in remote} == {"EXTERNAL_PREREQUISITES_NOT_MET"}
    assert len({r.record for r in got}) == 30


def test_lane_overrides_are_checked_and_applied(tmp_path):
    dataset = dataset_of(tmp_path, ["Peru"])
    registry = fake_registry(Flaky(failures=0))
    items = [bind_test(registry.info("VALIDATION_LOCAL_FAKE"), dataset.terms)]
    with pytest.raises(ValueError, match="unknown lane"):
        list(execute(dataset, items, registry, scheduling=Scheduling(lane_overrides={"x": "gpu"})))
    stats = RunStats()
    scheduling = Scheduling(lane_overrides={"VALIDATION_LOCAL_FAKE": NETWORK})
    list(execute(dataset, items, registry, scheduling=scheduling, stats=stats))
    assert dict(stats.calls_by_lane) == {NETWORK: 1}


def test_progress_prints_at_intervals_and_always_reports_trouble():
    class Out:
        text = ""

        def write(self, text: str) -> int:
            self.text += text
            return len(text)

    clock, out, stats = Clock(), Out(), RunStats()
    progress = Progress(stats, out, interval=5.0, clock=clock, enabled=False)  # type: ignore[arg-type]
    stats.records = 10
    clock.now = 6.0
    progress.tick()
    progress.finish()
    assert out.text == ""
    stats.service_failures = 1
    progress.finish()
    assert "1 service failures" in out.text
    shown = Progress(stats, out, interval=5.0, clock=clock)  # type: ignore[arg-type]
    clock.now = 12.0
    shown.tick()
    assert "progress: 10 records" in out.text
