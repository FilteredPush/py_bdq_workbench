import functools
import json
from pathlib import Path

import pytest
from bdq_qc.ffdq import DQResponse, Registry, Request, Response, discover

from bdq_workbench.cli import main
from bdq_workbench.ingest import read_delimited
from bdq_workbench.run import ERROR, bind_test, execute
from bdq_workbench.terms import TermResolver

FIXTURE = Path(__file__).parent / "fixtures" / "gbif_vocabularies.json"
VOCAB = "VALIDATION_ESTABLISHMENTMEANS_STANDARD"
LOCAL = "VALIDATION_OCCURRENCEID_NOTEMPTY"
GBIF = "gbif-vocabularies"


def concepts(names):
    results = [{"name": n, "deprecated": None, "labels": {}} for n in names]
    body = {"offset": 0, "limit": 1000, "endOfRecords": True, "results": results}
    return Response(200, json.dumps(body))


class FakeTransport:
    def __init__(self, names=("native", "introduced")):
        self.names, self.calls = names, []

    def __call__(self, request: Request, timeout: float) -> Response:
        self.calls.append(request.key)
        return concepts(self.names)


def refuse(request, timeout):
    raise AssertionError("no request may be sent")


def data(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "in.csv"
    path.write_text(text, encoding="utf-8")
    return path


def rows(path: Path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def run(tmp_path, csv, *args, **kwargs):
    out = tmp_path / "out.jsonl"
    code = main(["run", str(data(tmp_path, csv)), "-o", str(out), *args], **kwargs)
    return code, out


def test_no_flags_uses_cached_live_providers(tmp_path, capsys):
    transport = FakeTransport()
    csv = "establishmentMeans\nnative\nnative\nmystery\n"
    code, out = run(
        tmp_path, csv, "--tests", VOCAB, provider_options={"transport": transport, "retries": 0}
    )
    assert code == 0
    assert [r["result"] for r in rows(out)] == ["COMPLIANT", "COMPLIANT", "NOT_COMPLIANT"]
    assert len(transport.calls) == 1  # one fetch, then the cache answers
    assert "Traceback" not in capsys.readouterr().err


def test_no_network_before_a_test_needs_it(tmp_path):
    code, _ = run(
        tmp_path,
        "occurrenceID\nx\n",
        "--tests",
        LOCAL,
        provider_options={"transport": refuse},
    )
    assert code == 0


def test_unknown_live_provider_is_a_clean_error(tmp_path, capsys):
    code, _ = run(tmp_path, "occurrenceID\nx\n", "--tests", LOCAL, "--live", "nonesuch")
    err = capsys.readouterr().err
    assert code == 2
    assert err.count("\n") == 1 and err.startswith("bdq-workbench: ") and "nonesuch" in err


def test_missing_provider_is_a_one_line_preflight_error(tmp_path, capsys):
    out = tmp_path / "out.jsonl"
    code, _ = run(
        tmp_path,
        "establishmentMeans\nnative\n",
        "--tests",
        VOCAB,
        "--replay",
        f"other-authority={FIXTURE}",
    )
    err = capsys.readouterr().err.strip().splitlines()[-1]
    assert code == 2
    assert err == (
        f"bdq-workbench: missing provider(s) for the selected Tests: {GBIF} "
        "(the --replay/--live context lacks it)"
    )
    assert not out.exists() or out.read_text() == ""


@pytest.mark.parametrize("preflight", [False, True])
def test_missing_spatial_data_is_an_actionable_preflight_error(
    tmp_path, monkeypatch, capsys, preflight
):
    monkeypatch.setenv("BDQ_QC_DATA", str(tmp_path / "spatial"))
    args = [
        "--tests",
        "VALIDATION_COORDINATESCOUNTRYCODE_CONSISTENT",
        *(("--preflight",) if preflight else ()),
    ]
    code, out = run(
        tmp_path,
        "decimalLatitude,decimalLongitude,countryCode\n0,0,GB\n",
        *args,
    )
    err = capsys.readouterr().err
    assert code == 2
    assert "merged_countries_and_eez" in err
    assert str(tmp_path / "spatial") in err
    assert "bdq-qc-data fetch" in err and "Traceback" not in err
    assert not out.exists() or out.read_text() == ""


def test_replay_is_strict_with_no_network_fallback(tmp_path, capsys):
    csv = "establishmentMeans\nnative\nmystery\n"
    code, out = run(tmp_path, csv, "--tests", VOCAB, "--replay", f"{GBIF}={FIXTURE}")
    assert code == 0
    assert [r["result"] for r in rows(out)] == ["COMPLIANT", "NOT_COMPLIANT"]
    # An unrecorded request is never answered, and never sent to the network.
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({**json.loads(FIXTURE.read_text()), "entries": []}))
    code, out = run(
        tmp_path,
        csv,
        "--tests",
        VOCAB,
        "--replay",
        f"{GBIF}={empty}",
        provider_options={"transport": refuse},
    )
    assert code == 0
    assert all(r["status"] != "RUN_HAS_RESULT" for r in rows(out))


@pytest.mark.parametrize("arg", ["nofile", f"{GBIF}=/no/such/file.json", f"{GBIF}={__file__}"])
def test_bad_replay_is_a_clean_error(tmp_path, capsys, arg):
    code, _ = run(tmp_path, "occurrenceID\nx\n", "--tests", LOCAL, "--replay", arg)
    err = capsys.readouterr().err
    assert code == 2 and "Traceback" not in err and err.startswith("bdq-workbench: ")


def test_exceptions_in_a_test_are_isolated(tmp_path):
    registry = discover()
    real = registry.run_test

    def flaky(identifier, record, parameters=None):
        if record.get("dwc:occurrenceID") == "boom":
            raise RuntimeError("kaput")
        if record.get("dwc:occurrenceID") == "odd":
            return "not a response"
        return real(identifier, record, parameters)

    registry.run_test = flaky  # type: ignore[method-assign]
    ds = read_delimited(data(tmp_path, "occurrenceID\nok\nboom\nodd\nok\n"), TermResolver())
    out = list(execute(ds, (bind_test(registry.info(LOCAL), ds.terms),), registry))
    assert [r.status for r in out][0] == "RUN_HAS_RESULT"
    assert [r.status for r in out][1:3] == [ERROR, ERROR]
    assert out[1].comment == "RuntimeError: kaput" and out[1].result is None
    assert "not a DQResponse" in out[2].comment
    assert out[3].result == "COMPLIANT" and isinstance(out[3].typed, DQResponse)


def test_cli_reports_errors_and_continues(tmp_path, capsys, monkeypatch):
    real = Registry.lookup

    def flaky_lookup(self, identifier):
        function = real(self, identifier)

        @functools.wraps(function)
        def flaky(**kwargs):
            if "boom" in kwargs.values():
                raise ValueError("bad")
            return function(**kwargs)

        return flaky

    monkeypatch.setattr(Registry, "lookup", flaky_lookup)
    code, out = run(tmp_path, "occurrenceID\nboom\nfine\n", "--tests", LOCAL)
    assert code == 0
    assert [r["status"] for r in rows(out)] == ["ERROR", "RUN_HAS_RESULT"]
    assert "raised an error" in capsys.readouterr().out


def test_bare_run_needs_no_provider_configuration(tmp_path, capsys):
    from bdq_qc.providers import default_providers_override

    transport = FakeTransport()
    csv = "establishmentMeans\nnative\nmystery\nnative\n"
    with default_providers_override(transport=transport, retries=0):
        code, out = run(tmp_path, csv, "--tests", VOCAB)
    assert code == 0
    assert [r["result"] for r in rows(out)] == ["COMPLIANT", "NOT_COMPLIANT", "COMPLIANT"]
    assert len(transport.calls) == 1
    assert "unconfigured" not in capsys.readouterr().err


def test_bare_run_reports_service_failures_to_the_scheduler(tmp_path):
    from bdq_qc.providers import default_providers_override

    from bdq_workbench.run import ObservingContext
    from bdq_workbench.run.resilience import ServiceWatch

    def down(request, timeout):
        raise OSError("down")

    with default_providers_override(transport=down, retries=0):
        registry = discover().bind(ObservingContext())
        ServiceWatch.reset()
        response = registry.run_test(VOCAB, {"dwc:establishmentMeans": "native"}, {})
    assert response.status != "RUN_HAS_RESULT" and ServiceWatch.failed()


def test_preflight_flags_only_an_authority_the_library_lacks(tmp_path, monkeypatch, capsys):
    from bdq_qc.providers import standard

    code, _ = run(tmp_path, "establishmentMeans\nnative\n", "--tests", VOCAB, "--preflight")
    assert code == 0  # the library has a client: nothing to flag
    monkeypatch.setattr(standard, "_builders", {})
    code, _ = run(tmp_path, "establishmentMeans\nnative\n", "--tests", VOCAB, "--preflight")
    err = capsys.readouterr().err
    assert code == 2 and GBIF in err and "py_bdq_qc has no client" in err


def test_routed_executor_keeps_network_units_in_this_process():
    from concurrent.futures import Future

    from bdq_workbench.run.dispatch import RoutedExecutor, Unit

    class Spy:
        def __init__(self):
            self.seen = []

        def submit(self, units):
            self.seen.append(units)
            future: Future = Future()
            future.set_result([])
            return future

        def close(self):
            pass

    network, cpu = Spy(), Spy()
    routed = RoutedExecutor(network, cpu)
    routed.submit([Unit(("a",), "a", (), {}, "network")])
    routed.submit([Unit(("b",), "b", (), {}, "cpu")])
    assert [u[0].guid for u in network.seen] == ["a"]
    assert [u[0].guid for u in cpu.seen] == ["b"]
