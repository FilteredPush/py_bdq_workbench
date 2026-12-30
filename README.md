# py_bdq_workbench

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25811707.svg)](https://doi.org/10.5281/zenodo.25811707)
[![PyPI](https://img.shields.io/pypi/v/py-bdq-workbench.svg)](https://pypi.org/project/py-bdq-workbench/)

Python framework for executing the BDQ Tests implemented in
[py_bdq_qc](https://github.com/FilteredPush/py_bdq_qc) on Darwin Core input data
in Darwin Core Archive or Darwin Core Data Package form. It is a Test execution
framework in the sense of the
[BDQ implementers guide](https://bdq.tdwg.org/draft/docs/guide/implementers/index.html#66-responsibilities-of-a-test-execution-framework-non-normative):
it reads data, selects Tests by Use Case or Policy, binds data to the Tests,
runs them in the BDQ phases, aggregates the Responses into MultiRecord Measures,
and reports the results. It is the Python counterpart of the Java
[bdq_workbench](https://github.com/FilteredPush/bdq_workbench).

Status: 1.0.0. W0 to W12 are implemented and merged. See [CHANGELOG.md](CHANGELOG.md). See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the design,
the steps and the markers (WB-A to WB-E) that the `py_bdq_qc` plan depends on.

## Installation and spatial prerequisites

Requires Python 3.10 or later. Install from
[PyPI](https://pypi.org/project/py-bdq-workbench/) in a virtual environment; this
also installs [py-bdq-qc](https://pypi.org/project/py-bdq-qc/):

```sh
python -m venv .venv && . .venv/bin/activate
pip install py-bdq-workbench              # add '[xlsx]' for --xlsx
bdq-qc-data fetch                         # about 55 MB of spatial data, once
bdq-qc-data status                        # must print: complete
bdq-workbench --version
```

To work on the workbench from a checkout, with a checkout of the library if you
are changing both:

```sh
git clone https://github.com/FilteredPush/py_bdq_workbench.git && cd py_bdq_workbench
python -m venv .venv && . .venv/bin/activate
pip install -e /path/to/py_bdq_qc[geo]    # optional: a library checkout instead of the PyPI release
pip install -e '.[xlsx]'
```

Installing the workbench pulls in `py-bdq-qc[geo]`, `rdflib` and `pyyaml`. Extras:
`xlsx` (openpyxl, for `--xlsx`), `test`, `dev` (tests, ruff, mypy). The desktop GUI
also needs tkinter, which ships with most Python builds (Debian/Ubuntu:
`sudo apt install python3-tk`) and a display.

The six spatial Tests also require about 55 MB of pinned local shapefiles, which
are not bundled or downloaded automatically. The default directory is
`~/.local/share/bdq-qc`; set `BDQ_QC_DATA` to use a different one
(`bdq-qc-data path` prints the directory in force). Preflight checks the selected
Tests' declared dataset requirements and stops before writing output if Shapely or a
required dataset is missing. The error names the data directory and gives the
installation or `bdq-qc-data fetch` remedy. Tests that consult a network service
(Catalogue of Life, GBIF, WoRMS, IRMNG, Getty TGN, AnnoSys) need Internet access; when
a service is down they return `EXTERNAL_PREREQUISITES_NOT_MET`.

Quick start:

```sh
bdq-workbench run occurrences.csv --tests all -o responses.jsonl --report report.html
```

## Usage

Run SingleRecord Tests on a CSV/TSV file whose headers are Darwin Core terms:

```
bdq-workbench run occurrences.csv --tests all -o responses.jsonl
bdq-workbench run occurrences.csv --tests VALIDATION_SEX_STANDARD \
    --param bdqval:sourceAuthority=...
```

Source authorities: each Test chooses its own from its `bdqval:sourceAuthority`
Parameter (or the default for that Parameter), and asks the live service itself;
caching is built in and nothing is fetched until a Test needs it. No provider flags or
configuration are needed, and a bare run does not report `unconfigured` rows. Before
running, the workbench checks that the library has a client for every authority the
selected Tests consult and otherwise stops with a one-line error (exit status 2).
`--replay NAME=FILE` and `--live NAME` are development overrides that bind a strict
context (replay answers from a recorded fixture, for example
`tests/fixtures/gbif_vocabularies.json`, with no network fallback; neither is an offline
mode for datasets).

A Test that raises on a record gets an `ERROR` Response for that record (the exception
in the comment) and the run continues; the summary and report list such Tests.

Select Tests by Use Case from the packaged BDQ baseline RDF: `bdq-workbench use-cases`
lists them; `bdq-workbench run FILE --use-case Alien-Species` runs the Use Case's
implemented SingleRecord Tests and gives every record an `UNABLE_TO_RUN` Response for
Tests with no implementation; `--preflight` shows the binding without running;
`--definitions FILE` supplies other RDF. MultiRecord Measures are described below.

Amendments: when Amendments are selected, Validations and Issues run on the original
values (`PRE_AMENDMENT`), Amendments run one at a time in dependency order on a
working copy (`AMENDMENT`), and Validations and Issues run again on the amended
values (`POST_AMENDMENT`). A second Amendment proposing a different value for a term
an earlier one changed is reported as a conflict and not applied. `--amended-csv FILE`
writes the final data and `--changes FILE` the proposed changes.

Input: a CSV/TSV file, a Darwin Core Archive (zip or directory; `meta.xml` with a core
and extensions) or a Data Package (`datapackage.json`, directory or zip). All values stay
strings. By default only the grain table is read (the occurrences, else the core) and a
note says which related tables were not joined. A dataset view joins related tables to
the grain table, one row per grain record:

```
bdq-workbench inspect event-core.zip --counts        # tables, columns, relationships
bdq-workbench suggest-view event-core.zip -o view.yaml   # review, edit, keep
bdq-workbench run event-core.zip --view view.yaml --tests all
bdq-workbench run event-core.zip --auto-view --join-policy media=aggregate --tests all
```

Join policies, for a record with several related rows: `error` (stop, naming the
rows), `first`, `last`, `aggregate` (non-empty values joined with ` | `), `reject`
(the value is empty) and `expand` (one record per related row; at most one table).
`suggest-view` uses `first` only where the data show no record with several rows and
`error` otherwise; `--auto-view` defaults to `first`. A saved view carries a
fingerprint of the tables and columns and is refused for a different dataset. Reports
cite the source file and line of joined values (XLSX Initial Values: `Source` and
`Joined rows`). Limits: direct (one-hop) relationships only; remote schemas, remote
resources and inline data of a Data Package are skipped with a note; `expand` does not
roll results back up to the grain record.

Options: `--tests` (labels, GUIDs or `all`), `--param TERM=VALUE`,
`--filter TERM=V1|V2`, `--live NAME`, `--replay NAME=FILE`, `--summary FILE`,
`--workers N`, `--processes N`, `--no-dedup`, `--network-limit N`, `--retries N`,
`--retry-delay SECONDS`, `--lane TEST=cpu|network` and `--progress`.
Output is one JSON line per record and Test, and a text summary on stdout.

### Command reference

`bdq-workbench COMMAND --help` prints the options of each command. Exit status: 0
success (Test outcomes do not affect it); 1 a worker process died; 2 a
usage, input, preflight or configuration error (message on standard error).

| Command | Purpose |
|---|---|
| `run INPUT` | Run Tests, write the outputs and print a text summary. |
| `run-test INPUT LABEL` | Run one Test alone and list its Responses. |
| `parameters` | List the Parameters of Tests; read and write parameter files. |
| `use-cases` | List the Use Cases and their Policy sizes. |
| `inspect INPUT` | List the tables, row types and relationships of an archive or package. |
| `suggest-view INPUT` | Suggest a dataset view as YAML. |
| `gui [DATASET]` | Open the desktop GUI (same as `bdq-workbench-gui`). |

`--version` is accepted by `bdq-workbench` and `bdq-workbench-gui`.

**`run INPUT`** (CSV/TSV, Darwin Core Archive or Data Package).

| Group | Options |
|---|---|
| Input | `--table NAME` grain table (default `occurrences`); `--view FILE` dataset view; `--auto-view`; `--join-policy [TABLE=]POLICY` (`error`, `first`, `last`, `aggregate`, `reject`, `expand`); `--save-view FILE` write the view used; `--filter TERM=V1\|V2` keep matching records |
| Tests | `--tests LABEL[,LABEL]` labels, GUIDs or `all`; `--use-case NAME`; `--definitions FILE` other Use Case/Policy RDF; `--exclude LABEL[,LABEL]`; `--skip-unbound`; `--preflight` show the binding and stop |
| Parameters | `--param TERM=VALUE`; `--parameters FILE` (`--param` overrides) |
| Outputs | `-o FILE` Responses (JSON Lines); `--changes FILE`; `--amended-csv FILE`; `--measures FILE`; `--measure-phase PRE_AMENDMENT\|POST_AMENDMENT`; `--report FILE` (`.md`, `.txt`, `.html`); `--rdf FILE` (`.ttl`, `.jsonld`); `--xlsx FILE`; `--report-date TEXT`; `--summary FILE` |
| Execution | `--workers N`; `--processes N`; `--start-method {fork,spawn,forkserver}`; `--network-limit N`; `--retries N`; `--retry-delay SECONDS`; `--lane TEST=cpu\|network`; `--progress`; `--no-dedup` |
| Development | `--replay NAME=FILE`; `--live NAME` |

**`run-test INPUT LABEL`** takes `--table`, `--view`, `--auto-view`, `--join-policy`,
`--param`, `--parameters`, `--filter`, `--replay`, `--live`, `--limit N` (first N records)
and `--show N` (Responses listed, default 10).

**`parameters`** takes `--tests`, `--parameters FILE` (read), `--param` and `-o FILE`
(write the values in force). **`inspect INPUT`** takes `--counts`. **`suggest-view
INPUT`** takes `--table`, `--terms T1,T2`, `--join-policy` and `-o FILE`.
**`use-cases`** takes `--definitions FILE`.

### Speed

Each Test runs once per distinct tuple of the values it declares (Acted Upon,
Consulted, Parameters; exact string equality) and its Response is given to every
record with that tuple; this holds for Amendments (the POST phase asks again with the
amended values) and counting Measures (which count each record's own Responses and
are never deduplicated). `--workers N` runs Tests on N threads, the distinct tuples of
the Tests dispatched round-robin. The output (Responses, changes, amended CSV, Measures,
reports) is byte-identical for every `--workers` and with or without `--no-dedup`, which
runs each Test on every record. Threads share one interpreter lock, so they pay off for
Tests that wait on a service, not for pure-Python ones. `python scripts/benchmark.py`
prints the speedups (it is not run by CI).

`--processes N` runs the Tests on N worker processes instead (not combined with
`--workers`). Each worker builds its own registry (from the `--replay` / `--live` options, if any), so
nothing live is pickled. Tests that consult a provider run on threads in the main
process, so there is one provider cache and one request spacing (ChecklistBank allows
one request a second) however many processes; the workers run the others; units of work are plain data (Test GUID, Parameters,
declared values). With replayed or offline providers (`--replay` without `--live`) the
workers also run the counting Measures and render the output lines, in chunks of 500
records; the main process reads the records, writes the chunks in input order and merges
their summaries, so the output is byte-identical to the serial run (`--start-method spawn`
and `fork` are both tested). Live providers keep the retrying, throttled path in the main
process. See the plan (W12 re-benchmark) for measurements with py_bdq_qc 1.0.0: 100,000 records in
90 s on 4 processes (2.2x the serial dedup run), peak memory under 650 MB; the 1,000,000-record
run of W9a (11 minutes) was not repeated.

Tests that consult a provider run in the *network* lane, the others in the *cpu* lane
(`--lane` overrides it). A provider call that raises `ServiceUnavailable` is a service
failure: the call is retried after an exponential backoff with jitter (`--retries`,
`--retry-delay`), the lane's concurrency limit (`--network-limit`, default the workers)
is halved and regained one per success, and after five consecutive failures a circuit
breaker holds the lane for a doubling cooldown, then lets one probe through. A lane that
keeps failing is abandoned: its remaining calls answer `EXTERNAL_PREREQUISITES_NOT_MET`
without being made. A Test that returns that status for another reason is never retried.
`--progress` reports progress and run statistics on standard error (trouble is always
reported). Memory does not grow with the input: MultiRecord Measures are aggregated
incrementally (one Response per distinct outcome and its count), and the memo is emptied
past 500,000 entries. `python scripts/scale_benchmark.py`
generates a large synthetic file and reports throughput, speedup, peak memory and output
hashes for per-record, dedup, threads and processes (not run by CI).

### Application facade, parameter files and single-Test runs

`bdq_workbench.app` is the library behind the command line and the desktop GUI; it
imports no GUI toolkit. `Workbench.prepare` opens, filters and binds (the preflight:
`rows()`, `text()`), `Workbench.run` runs and writes the outputs, and `run_isolated` runs
one Test alone and keeps its Responses. Each takes a `ProgressListener` (phases, records
done, notes, warnings) and a `CancellationToken`; a cancelled run returns with
`cancelled` set, leaves partial outputs and writes no reports (cancellation is checked
between chunks of records). `FilterBuilder`, `ViewBuilder`, `distinct_values` and
`schema_outline` are the builders' logic.

```
bdq-workbench parameters --tests VALIDATION_SEX_STANDARD --param bdqval:sourceAuthority=X -o p.yaml
bdq-workbench run occurrences.csv --tests all --parameters p.yaml --skip-unbound --exclude LABEL
bdq-workbench run-test occurrences.csv VALIDATION_SEX_STANDARD --limit 100 --show 5
```

A parameter file is YAML (`bdq_parameters: 1`, `parameters: {term: value}`); `--param`
overrides it. `--exclude` and `--skip-unbound` leave Tests out after preflight.

### Desktop GUI

```
bdq-workbench-gui [DATASET]      # or: bdq-workbench gui [DATASET]
```

A tkinter window over the same facade, in the workflow order of its tabs: dataset (CSV/TSV,
Darwin Core Archive or Data Package), Use Case and Tests, record filters, dataset view,
Parameters, preflight grid and run (live phases, progress, Cancel; a Test can also be run
alone on the first N records), and results (summary, files written, open the report).
Long work runs on a worker thread. tkinter is optional: without it (on Debian/Ubuntu,
`sudo apt install python3-tk`) or without a display the command prints a message and exits
with status 2; everything else works. The logic is in `bdq_workbench.gui.viewmodels`, which
does not import tkinter. CI runs the window under Xvfb (`xvfb-run -a pytest
tests/test_gui_display.py`).

## Development

```
python -m venv .venv && . .venv/bin/activate
pip install -e '/path/to/py_bdq_qc[geo]'  # optional: a library checkout instead of the PyPI release
pip install -e '.[dev]'
bdq-qc-data fetch                         # mandatory local spatial datasets
ruff check . && ruff format --check . && mypy && pytest
```

CI (`.github/workflows/ci.yml`) runs these on Python 3.10 to 3.13, caches and
fetches the spatial datasets, and builds the wheel.

### AI-assisted development

The design, code, and `IMPLEMENTATION_PLAN.md` of this project are developed
with AI assistance, directed and reviewed by the maintainers. The models used so
far, through GitHub Copilot, are Claude Sonnet 5.5 (`claude-sonnet-5.5`),
Kimi K3.1 Pro (`kimi-k3.1-pro`), and GPT-6 Luna (`gpt-6-luna`). Correctness is
established by the tests and by the BDQ conformance data, not by the assistance
used to write the code.

## License

Apache License 2.0; see [LICENSE](LICENSE).

### Measures and reports

`--tests` also accepts MultiRecord Measure labels or GUIDs (and `all` includes the Measures of the implemented Tests). Measures aggregate the Responses of their Validation (post-amendment when Amendments run; `--measure-phase PRE_AMENDMENT|POST_AMENDMENT` overrides). The four SingleRecord counting Measures (`MEASURE_AMENDMENTS_PROPOSED`, `MEASURE_VALIDATIONTESTS_COMPLIANT`, `_NOTCOMPLIANT`, `_PREREQUISITESNOTMET`) are different: they count the Responses of the Tests run on the same record, so each record gets their results (kind `Measure`, in the Responses output, not in `--measures`) after the Tests of each phase, and only Tests that ran are counted. `--measures FILE` writes the MultiRecord results as JSON Lines; `--report FILE` writes a human-readable report: Markdown, plain text for `.txt`, or a self-contained HTML report with inline SVG charts for `.html` (no scripts and no network access).

Other reports, all built from the same run summary:

- `--rdf FILE` writes RDF of the run, its Use Case, Tests (`bdqtest` IRIs, `bdqffdq` classes, version IRIs, the implementation named) and Measures, as Turtle, or JSON-LD for `.jsonld`. It uses `rdflib`, which is a core dependency because the packaged baseline is RDF.
- `--xlsx FILE` writes an Excel workbook (Summary, Tests, Measures, Amendments, Attention, Validations, Issues, Amendment Responses, Unresolved, Initial Values, and Final Values with `--amended-csv`). It needs the optional extra: `pip install 'py-bdq-workbench[xlsx]'`; without it `--xlsx` stops with a one-line error. Data sheets stream and stop at 100,000 rows with a note; the JSON Lines hold everything.

Records marked as synthetic or modified example data under the BDQ synthetic-data guide (`collectionCode` "Synthetic Example" or "Modified Example", the guide's `collectionID` values, `relationshipOfResource`, or the `example.org` institution) are counted, and a warning at the head of every report and the text summary says such data is not actual biodiversity data. Every report ends with provenance: workbench, `py_bdq_qc` and baseline versions, input file name and SHA-256, provider configuration and date. With `--report-date TEXT` fixing the date, the same run gives byte-identical reports in every format (XLSX archive timestamps and properties are fixed).

### Conformance with `bdq-run`

`python tests/conformance.py [CSV]` runs the implemented SingleRecord Tests through the
workbench and `bdq-run` on the rows of a TG2 validation CSV (default: the BDQ reference
copy beside this checkout; the pinned extract `tests/fixtures/tg2_validation_extract.csv`
is used in CI) with strict replay of the nine recorded provider fixtures listed in
`tests/fixtures/PROVENANCE.md`. Responses are matched by `dataID` and Label and
compared as `(status, result)`: no result is the empty string, AMENDED and
FILLED_IN results are canonical JSON, comments are not compared. It exits 1 on
any difference.

The separate Java workbench differential is documented in
`scripts/differential/README.md`: 910 SingleRecord Responses on each side, 900
equal and 10 explained upstream Java working-copy discrepancies. The synthetic
input, comparator and review are versioned with the project.
