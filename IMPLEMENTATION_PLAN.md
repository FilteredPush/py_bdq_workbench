# py_bdq_workbench implementation plan

Status: active, revised 2026-12-28 for W12 release readiness. W0-W11b are
implemented, including the application facade, desktop GUI, reports,
relational ingest, parallel execution and real MultiRecord integration. WB-A,
WB-B, WB-D and WB-E are met; WB-C conformance is met for TIME, NAME and SPACE.
W12 is in progress: Java feature parity, documentation, actionable local-data
preflight and release readiness. W6a (per-record counting Measures) fixed the
Step 4 integration defect (issue #13).
Repository: https://github.com/FilteredPush/py_bdq_workbench (distribution
`py-bdq-workbench`, import name `bdq_workbench`).

## Repository write boundary (hard constraint)

Work under this plan may modify only `FilteredPush/py_bdq_workbench` and
`FilteredPush/py_bdq_qc`. Every other repository is reference-only, including
`tdwg/bdq`, `rs.tdwg.org`, the Java `_qc` libraries, `kurator-ffdq`,
`bdqtestrunner`, and Java `bdq_workbench`. Reference-only means no file edits,
generated output, branches, commits, tags, pushes, pull requests, issue edits,
or issue comments. Never change source RDF, validation CSVs, Java code, or
Java expected output to make Python agree.

Read, copy with provenance, or execute reference material where needed. Keep
scratch output outside reference checkouts. Record discrepancies and baseline
decisions in this repository or the companion library. Hand any required
external correction to the user as a finding; do not make it under this plan.

## Provider policy

Development tests use small, targeted, versioned recordings of the exact
source-authority requests exercised when validating implementations,
especially against the Test validation CSVs. Replay is offline and strict,
with no live fallback. These recordings are development-only validation
fixtures, not a supported offline mode for evaluating arbitrary datasets and
not dataset-run provenance. Other focused unit tests may use fake providers.

Normal evaluation of arbitrary datasets uses live source authorities with
bounded, thread-safe, single-flight response caching. Duplicate lookups
coalesce; successful answers remain cached within the configured bounds;
failures follow the short backoff semantics and never become scientific
negatives. Dataset caches are ephemeral per context/process, not persistent
cross-run authority snapshots. Do not add a production response-recording mode
or replayable dataset-run artifact.

Source-authority selection is internal to each Test (maintainer, 2026-12-28;
py_bdq_qc #43/PR #44; workbench #29). A Test takes its authority from its own
`bdqval:sourceAuthority` Parameter, or its default for that Parameter, and the
library resolves that Test's cached live provider lazily, once per process, with
no network at import, discovery or binding. No caller, the workbench and GUI
included, chooses, configures or binds authorities, and a normal run needs no
provider flag or option. *Source authority* (a Parameter value, chosen inside the
Test) is separate from *transport* (how requests are made: live HTTP, or a
recording in development). `--replay NAME=FILE`, `--replay-dir` and `--live NAME`
are strict development overrides: they bind a context, which then supplies exactly
its providers, with no fallback to the network. Preflight (`Registry.check_providers`)
flags only a provider the library has no client for (or, under an override, one
the bound context lacks), in one line and exit status 2, never a traceback.
`unconfigured` is not a normal outcome.

Process pool: a provider, its cache and its request spacing (ChecklistBank
one request a second, Getty ten a second) are process-local. The workbench
therefore runs Tests that consult a provider on threads in the main process
(one cache, one throttle, however many `--processes`); worker processes run only
Tests that consult none (and, under `--replay`, everything), so N processes never
multiply the request rate or repeat a lookup.

Decisions of the maintainer (2026-12-28): a GUI is wanted; a process pool is
wanted for 1.0; all features of the Java `bdq_workbench` are to be provided;
a human-readable report is required; this plan lives at the repository root.

`py_bdq_workbench` is a Test execution framework (BDQ implementers guide
[§6.6](https://bdq.tdwg.org/draft/docs/guide/implementers/index.html#66-responsibilities-of-a-test-execution-framework-non-normative))
for Python. It reads Darwin Core data, selects Tests by Use Case or Policy,
binds data to the Test implementations that `py_bdq_qc` registers, runs them in
the BDQ phases, aggregates the Responses into MultiRecord Measures, and reports
the results. It is the Python counterpart of the Java `bdq_workbench` and the
first consumer of `py_bdq_qc`, whose plan defines it as a separate project
that depends on `py_bdq_qc` and never the reverse (`py_bdq_qc`
`IMPLEMENTATION_PLAN.md` §8). It also supplies the availability markers WB-A
to WB-E that gate steps of that plan.

## 1. Goals and boundaries

**Goals**

1. Run BDQ Tests over real Darwin Core Archives and Darwin Core Data Packages
   from the command line, producing Responses and reports equivalent in content
   to the Java workbench's.
2. Be the reference Python framework for the Test API contract: if a Test cannot
   be driven correctly from its registry metadata alone, that is a `py_bdq_qc`
   defect, found here and fixed there.
3. Provide every feature of the Java `bdq_workbench` (README, 0.2.x): the
   command line, the desktop GUI with its preflight, filter and view builders,
   parameter editing and saving, isolated single-Test runs, the reports and
   charts, distinct-value reduction, scheduling and resilience.
4. Handle production scale (millions of records, heavily repeated values) through
   distinct-tuple deduplication and parallel execution, with Responses identical
   to a sequential, per-record run (guide §6.2, §6.6.1).
5. Make runs reproducible: record the baseline, library versions, parameters,
   provider configuration, and authority/dataset identifiers. Targeted recorded
   responses are development-only validation fixtures, not persistent
   arbitrary-dataset run artifacts.

**Out of scope**

- Any Test logic. Tests, authority providers and the Empty rule live in
  `py_bdq_qc`. The workbench never reimplements a Test, never interprets a
  Response in place of a Test, and never converts string serializations of null
  (`"null"`, `"\N"`) to `None` unless the user turns on an explicit, reported
  input-cleaning option (the guide assigns that choice to the framework).
- Persistent services, databases and web hosting.

**Authorities.** The BDQ guide, the `bdqffdq`/`bdqtest`/`bdquc` RDF and the Use
Case XML define behavior. The Java workbench README is the behavioral reference
for reports and scheduling, not a requirement to copy its internals. Where the
two differ, follow the guide and record the difference in a ledger like the one
in `py_bdq_qc`.

## 2. Division of responsibility

Following guide §6.5.1 and §6.6:

| Responsibility | Owner |
|---|---|
| Test logic, parameter defaults, Response status and result, Empty | `py_bdq_qc` |
| Authority providers, their caches and single-flight lookups | `py_bdq_qc` (providers) |
| Test metadata: label, GUID, version IRI, kind, Acted Upon, Consulted, Parameters | `py_bdq_qc` registry (generated from the RDF) |
| Reading input, relational views, identifying records | workbench |
| Selecting Tests from a Use Case or Policy; supplying Parameters | workbench |
| Binding data to arguments by Information Element | workbench |
| Phases, Amendment order, applying Amendments to a working copy | workbench |
| Distinct-tuple aggregation, parallelism, retry and throttling policy | workbench |
| MultiRecord input assembly: which Responses feed which Measure | workbench |
| Reports, exports, annotations | workbench |

Tests never raise to the framework (guide §6.5.1). Anything that does raise is
caught by the registry guard in `py_bdq_qc` and is a defect report, not a
workbench error path. The workbench still isolates any unexpected escaping
per-Test exception, reports it clearly as a defect, and continues other work.
It handles `ConfigurationError` itself because that means the workbench built
the `Context` wrongly: public metadata names each Test's required providers,
and preflight reports missing names before execution. A configuration failure
produces a concise diagnostic and nonzero exit, never a traceback or an
apparently successful partial run.

## 3. Design

### 3.1 Package shape

```
py_bdq_workbench/
  pyproject.toml            depends on py_bdq_qc; optional extras: xlsx, parquet, dev
  src/bdq_workbench/
    model/       records, dataset, responses, run summary (typed dataclasses)
    ingest/      DwC-A (meta.xml), Data Package, delimited readers, relational views
    policy/      Use Case / Policy / Test resolution from the pinned RDF
    binding/     registry metadata -> bound invocations, with diagnostics
    execution/   phases, groups, schedulers, resilience, Amendment application
    measures/    MultiRecord input assembly and Measure evaluation
    reporting/   text, JSONL, CSV, RDF, XLSX, HTML/Markdown, synthetic-data checks
    cli/         bdq-workbench command, configuration loading
  tests/
```

Everything the workbench needs from `py_bdq_qc` comes through its public API
(`discover`, `Registry.bind`, `TestInfo`/`ArgumentInfo`, `DQResponse`,
`ResultState`, `Context`, providers, `standard_tests`, `multirecord_measures`,
`parse_response_list`). The workbench must not import `bdq_qc.date`, `bdq_qc.sciname`
and so on. A test enforces that.

### 3.2 Data model

- A record is a mapping from Darwin Core term to `str | None`; a term that is
  absent from the data is `None` (this matches the `py_bdq_qc` input rule).
  Values are never typed by the workbench.
- Each record keeps its identification (data file, line, `occurrenceID`,
  `institutionCode:collectionCode:catalogNumber`) and the originating rows
  for relational views, so reports can cite where a value came from.
- A run keeps the **initial** record and a **working** copy. Only Amendments
  change the working copy; initial values stay available to every report.
- Responses are immutable: record id, label, GUID, version IRI, kind, phase,
  parameter values used (only non-default values matter for reporting, guide
  §6.1.2), status, result, comment, and the invocation provenance
  (`py_bdq_qc` version, provider ids).

### 3.3 Input

- Darwin Core Archive: `meta.xml`, core and extension files, delimiter and
  quoting options, NUL-safe reading (the conformance file contains raw NUL bytes),
  streaming rather than loading the archive into memory.
- Darwin Core Data Package: resources, foreign keys, dialects.
- Relational input uses a dataset view: a grain table plus related rows joined
  by an explicit join policy (`ERROR`, `EXPAND`, first/last), as in the Java
  workbench; a view can be suggested, saved and reloaded as YAML.
- Plain CSV/TSV files of Darwin Core terms, including the BDQ conformance CSV
  files (used by the differential check, §6).
- Exact-match record filters applied before execution, with counts reported.
- Synthetic and modified-data marker detection per the BDQ synthetic data guide,
  reported at the head of every report.

Candidate dependencies: standard library `csv`, `zipfile`, `xml.etree`; `rdflib`
for the pinned RDF; `openpyxl` (or `xlsxwriter`) for XLSX as an optional extra;
`pyyaml` for configuration. Pandas is not required for the core path because
streaming and exact strings matter more than speed of tabular manipulation. Decide
and record in the dependency note at W0.

### 3.4 Policy resolution

- Load the Use Case, Policy and Test relationships from RDF pinned to a
  baseline (reuse the `bdq_qc.baseline` pin so both projects name the same
  `tdwg/bdq` commit). Offer a user-supplied RDF/Use Case override like the Java
  workbench.
- Output: an ordered set of Test labels with their Parameter values (the Policy's
  or the user's), and the Information Elements each needs. Tests with no
  implementation, or with unresolvable Parameters, are kept as **unresolved** and
  reported with a synthesized `UNABLE_TO_RUN` response, so the report is complete.
- Tests are selected as a set; the workbench warns when a MultiRecord Measure
  is selected without its Validation (the empty-set case: an empty set of
  Responses gives a vacuously true "every" statement, see `py_bdq_qc` plan
  Step 18). Warn at selection time rather than at result time.

### 3.5 Binding

For each selected Test, build a binding from `TestInfo`: for every
`ArgumentInfo`, `ActedUpon` and `Consulted` arguments take the record value for
the term (via a term resolver that accepts `dwc:x`, the full IRI or the local
name) and `Parameter` arguments take the user or Policy value, otherwise the
signature default. Diagnostics per argument: missing term (the argument gets
`None`, and the term is recorded as absent), missing Parameter, unsupported
Parameter value. A binding is `BOUND`, `PARTIAL` or `UNBOUND`, matching the Java
statuses, so reports can be compared.

The binding is a pure function of the declared Acted Upon, Consulted and
Parameter values. That is what makes aggregation by distinct tuple valid.

### 3.6 Execution

**Phases.** `PRE_AMENDMENT`, `AMENDMENT`, `POST_AMENDMENT` (guide §6.4.1). Within
AMENDMENT, Tests run one binding at a time in dependency order (guide §6.4.2),
applying each Amendment to the working copy before the next binding's groups are
formed, because one Amendment can change another's input. The Amendment
application follows guide §3.4.1 and §5.1.1: apply only the keys in the result,
and report conflicting proposals rather than silently picking one.

**Distinct-tuple aggregation.** For each binding, group the phase's records by the
exact tuple of declared input values and Parameters, invoke the Test once per group
and fan the Response out to every record in the group. Exact string equality, no
normalization. Partitions are cached per set of terms and shared across
bindings, and invalidated for changed terms after each Amendment. The final
response list has exactly one Response per record per Test, as in a per-record
run; `--dedup false` runs per record for debugging and comparison.

**Parallelism.**

- A scheduler with a worker pool: threads by default (the registry and bound
  registries are stateless and re-entrant, `py_bdq_qc` plan §1.3), with an
  process pool for CPU-bound Tests (required for 1.0, selected by a setting). Process mode builds the `Context`
  independently in each worker (`fork` and `spawn`), never pickling live clients;
  groups travel as plain tuples.
- Fair dispatch: bindings' groups are dispatched round-robin so one Test cannot
  fill every worker.
- Resource lanes: a binding is classified (local, likely external by a
  `bdqval:sourceAuthority`-like Parameter, unclassified, or an explicit
  override), each lane has a concurrency limit, and waiting work never occupies
  a worker. Adaptive throttling halves a lane's limit on transient external
  failures and restores it on success; a circuit breaker opens after consecutive
  failures, with a doubling cooldown and a probe; a lane that keeps failing is
  abandoned and its remaining groups get `EXTERNAL_PREREQUISITES_NOT_MET`
  without being invoked.
- Retries of transient external failures with exponential backoff and jitter on
  a timer, not a sleeping worker. Configuration failures never retry.
- PRE-to-POST reuse of Responses whose input tuple the Amendments did not touch.
- `asyncio` is not used for Test execution because Tests are synchronous; the
  scheduler is thread/process based. Providers may be asynchronous internally.

The Java workbench's `bdq.execution.*` settings are the starting vocabulary for
configuration names, so users moving between the two see the same options.

**Determinism.** Output order depends only on the input record order and the
Test order, never on scheduling. A test runs the same dataset with 1 and N
workers, with and without deduplication, and requires identical Responses
(py_bdq_qc plan §1.3, WB-E).

### 3.7 MultiRecord Measures

`py_bdq_qc` implements the 144 MultiRecord QA and QC Measures generically over
typed Response collections, and exposes the metadata that says which
SingleRecord Test's Responses each takes. The workbench:

1. collects the Responses of the relevant SingleRecord Test per Measure in one
   phase. The RDF does not carry the guide §6.6.1 phase choice per Measure
   Policy, so the default is post-Amendment when Amendments run and
   pre-Amendment otherwise; `--measure-phase` overrides it;
2. passes them to the registered Measure as typed lists, never as strings;
3. reports Measure results per Use Case. The 144 standard Measures contain no
   separate set of five built-in record-count Measures, so basic record counts
   appear in the report overview rather than being invented as standard Tests.

The empty-set question (a Measure selected without its Validation) follows the
TG2 decision recorded in `py_bdq_qc` Step 18; until then the workbench surfaces
the situation as a warning and does not invent an answer. W5 proves only the
assembly machinery with fake Measures; W5b verified the real Step 18
registrations through this path and closed WB-B.

#### Per-record counting Measures (W6a)

Four SingleRecord Measures (`MEASURE_AMENDMENTS_PROPOSED`, `MEASURE_VALIDATIONTESTS_COMPLIANT`,
`_NOTCOMPLIANT`, `_PREREQUISITESNOTMET`) count the Responses of the Tests run on the
same record. They are not Tests of the dataset and not MultiRecord Measures: the
executor runs them after the Tests of each phase and passes them that record's
`SourcedResponse` list (Test GUID, typed Response, record number). Validations are counted
before and after amendment (the Validation Responses of that phase),
Amendments in the `AMENDMENT` phase; with no Amendments the Amendment Measure gets an
empty set and counts 0 in `PRE_AMENDMENT`. Issue Responses are not counted. Only Tests
that ran are in the list (not selected, `UNABLE_TO_RUN` and `ERROR` Responses are absent),
so the counts describe what ran. Their per-record results are in the Responses output
with `kind` `Measure`, and reported apart from MultiRecord Measures: a "Per-record counting
Measures" report section (distribution of counts per phase), a `Record Measures` XLSX
sheet, and the RDF outcome counts per phase; they are excluded from "Results by Test".

### 3.8 Reporting

All reports are generated from one normalized run summary, so they cannot
disagree.

- Always: the response stream as JSON Lines (one Response per record per Test
  with provenance) and CSV; a text summary naming results with external
  prerequisites not met and any synthetic data markers.
- RDF/Turtle of the Responses and Measures using the `bdqffdq` model (`rdflib`);
  the same description of implementations as the `py_bdq_qc` registry's RDF
  export, so a report names the Test, version IRI and implementation used.
- XLSX workbook (optional extra) with Summary, Initial Values, Final Values,
  Measures, Validations, Amendments and Issues sheets, plus a companion file
  for unresolved and multi-record responses, written in a streaming mode so
  size is bounded. The Java workbench gets this from kurator-ffdq; the Python
  version writes the sheets itself and does not depend on Java.
- **Human-readable report (required).** A plain-text summary and a Markdown
  report are produced from the first run onward (W2 and W5), and an HTML version
  with charts at W6. They are written for a data manager, not a programmer: they
  name Tests by label, records by values from the data (`institutionCode:
  collectionCode:catalogNumber`, or the record identifier) with data file and
  line, state results with external prerequisites not met, and explain each
  count in words.
- Charts (optional `plots` extra, `matplotlib`): outcome histograms before and
  after Amendment, the count-Measure plots and the input-view diagram of the Java
  workbench.
- HTML and Markdown quality summaries: action items, pre/post differences,
  records with quality for the Use Case, per-Test problems before and after,
  empty Information Elements, amendments by number of records affected, and a
  capped list of records needing attention, with data file and line.
- Provenance footer: baseline commit, `py_bdq_qc` and workbench versions,
  Parameters in force, cached-live provider configuration and authority/dataset
  identifiers, and run settings. Recorded responses are development-only
  validation fixtures and are not arbitrary-dataset provenance.
- Presentation of results is the workbench's responsibility and never belongs in
  `py_bdq_qc`.

### 3.9 Desktop GUI

The GUI uses `tkinter` (standard library, so no extra install on most
platforms; the package stays importable without it) and is a thin layer over
the same facade the command line uses, in `bdq_workbench.app`: nothing in the GUI
may do what the CLI cannot. It provides the Java GUI's workflow: dataset and Use
Case selection; a schema and relationship pane with a record-filter builder and a
dataset-view builder with a flattened preview; preflight review (a grid of Tests
with implementation, binding and parameterization status); editing, saving and
loading Parameter values; continuing with only the runnable Tests; running one
bound Test in isolation; live progress per phase; cancellation (a gap in the Java
version); and a post-run summary with links to the saved reports. Long work runs
in a worker thread and reports progress through the same listener interface the
scheduler uses, so the GUI never blocks and is testable with a fake listener.
Layout code is kept separate from view-model code; the view models are
unit-tested without a display, and a small smoke test runs under a virtual
display in CI.

### 3.10 Command line and configuration

`bdq-workbench run --dataset FILE --usecase IRI|--policy IRI|--tests FILE`
with options for filters, view file, parameters file, workers, dedup, lanes,
retries, output directory, formats, and provider configuration. Normal
arbitrary-dataset evaluation binds nothing: each Test resolves its own source
authority and cached live provider (see Provider policy); response caching is
required behavior. `--replay NAME=FILE` remains development-only validation
tooling, using the same strict fixture format as `bdq-run`, and is not an
offline arbitrary-dataset evaluation mode. `--live NAME` is a development
override that binds only the named providers. A `--dry-run`/`--preflight` mode
stops after binding and provider checks and prints the diagnostics (the CLI form of the Java preflight grid).
Configuration comes from a YAML file, overridden by the environment, overridden
by flags; the effective configuration is written to the run's provenance.
Entry-point discovery of installed implementation packages through the
`bdq.tests` group is the default, with an explicit module list for restricted
runs.

## 4. Testing

Use separate development environments for the two Python repositories, or
install each repository's complete `.[dev]` extra before running its suite.
The workbench does not need the library's `rdf` extra at runtime; inability to
run the library's RDF tests in a workbench-only environment is an environment
setup issue, not a product integration defect.

- **Unit:** ingest edge cases (NUL bytes, quoting, missing `meta.xml` pieces),
  term resolution, binding diagnostics, group partitioning, Amendment ordering and
  conflicts, lane and circuit behavior with a fake clock, retry policy, each
  report writer.
- **Determinism and parallel equivalence:** sequential versus threads versus
  processes, dedup on versus off, on the same data; fault injection (a provider that
  fails or hangs part-way) proving each failure becomes a Response and never
  loses a record.
- **Development conformance replay:** starting at W5b, treat the BDQ conformance
  CSV files as validation inputs, run each currently implemented Test through
  the workbench and `bdq-run` with identical targeted recorded provider
  responses, and require the same normalized Responses by `dataID` and Label.
  Use pinned workbench-owned extracts in CI and the full reference CSVs for
  manual verification without modifying them. This proves binding by metadata;
  it is not replay evaluation of arbitrary datasets.
- **Differential against the Java workbench:** the same DwC-A and Use Case run
  through both with cached live authorities, comparing the normalized response
  stream and the Measures, with differences recorded in a ledger (moving
  external authorities, known Java discrepancies). Java is the canary for live
  service drift. Targeted response recordings stay on the validation-data path.
- **Property test:** varying a record field that no selected Test declares never
  changes any Response (guards the declared Information Elements and
  deduplication).
- **Scale and soak:** a benchmark generating 1,000,000 records at realistic
  repetition against deterministic stub providers; record throughput and
  memory; later changes must not regress it unexplained. Stubs are not recorded
  source-authority fixtures.
- All routine tests run offline by default against targeted development
  recordings or fake providers, like `py_bdq_qc`. Arbitrary-dataset acceptance
  runs use cached live authorities separately. CI covers Python 3.10 to 3.13
  and a package build.

## 5. Steps

Each step ends with the usual gate: ruff, ruff format, mypy, pytest, wheel
build, documentation updated, one branch and one pull request. Steps are sized
for one PR each.

| Step | Work | Gate and marker |
|---|---|---|
| W0 | Repository: license (Apache 2.0, as the FilteredPush libraries), `pyproject`, CI, README with the AI-assisted-development note, dependency note, ledger and plan, a pin of the BDQ baseline shared with `py_bdq_qc`. | CI green on an empty package that imports `bdq_qc` |
| W1 | Model and CSV/TSV ingest; a dataset of strings with `None` for absent terms; record identification; filters. | Round-trips the conformance CSVs |
| W2 | Binding and the minimal single-worker executor: bind by `TestInfo`, invoke, emit Responses as JSONL; `bdq-workbench run --tests`. Uses whatever Tests `py_bdq_qc` has implemented (Step 2's NotEmpty Tests are enough). | **WB-A met** (needed by `py_bdq_qc` Step 1b, Section 8). Report friction found against `py_bdq_qc` as issues |
| W3 | Policy resolution: Use Case and Policy RDF, Parameters, unresolved Tests with `UNABLE_TO_RUN` responses, `--preflight`. | Selects the same Test set as the Java workbench for each Use Case |
| W4 | Phases and Amendment application: working copy, ordering, conflicts, PRE and POST, initial versus final values. | **WB-C** (deterministic single-worker run over a domain's fixtures, per `py_bdq_qc` release) |
| W5 | MultiRecord input assembly machinery (Use Case/Policy selection, QA/QC aggregation of typed Responses through the library's Measure registrations); the plain-text and Markdown human-readable report. | Machinery tested with fake Measures; **WB-B pending** real registrations and W5b |
| W5a (implemented) | Provider and execution hardening: cached-live standard context for arbitrary datasets, public provider-requirements preflight, clean configuration failures, escaping-exception isolation, workbench-owned targeted development fixtures. | No-flags crash regression passes; cached-live and strict development replay behavior verified without real network |
| W5b (implemented) | Real MultiRecord integration after `py_bdq_qc` Step 18; cross-tool conformance comparison for all currently implemented SingleRecord Tests using identical development fixtures; deterministic output checks. | **WB-B met**: real Measures produce correct nonempty results and normalized Responses match `bdq-run` (190 of 190 on the pinned extract and the reference CSV) |
| W6 | Remaining reports: RDF, XLSX, HTML with charts; synthetic-data markers; provenance footer. | Reports reproducible byte for byte from a run summary |
| W7 | DwC-A and Data Package ingest, relational views and join policies; view suggestion. | **WB-D** (real-world relational input with cached-live authorities; ingest unit tests offline) - met, see the W7 entry |
| W8 (implemented) | Distinct-tuple deduplication, then the thread scheduler with fair dispatch. | Equivalent to per-record runs |
| W9 | Resource lanes, adaptive throttling, circuit breaker, retries, PRE-to-POST reuse, run statistics, process pool (required for 1.0); fault injection. **Implemented; WB-E met by W9a (see its ledger entry).** | **WB-E** with `py_bdq_qc` Step 19: scale benchmark, parallel equals sequential |
| W9b (implemented) | Library name and space coverage: workbench-owned copies of the library's five authority fixtures with provenance; conformance over all five providers and the full TG2 validation data; live NAME run as non-gating evidence. | **WB-C** for TIME, NAME and SPACE (13a, 13b): 0 differences against `bdq-run` (see the W9b entry) |
| W10 (implemented) | Application facade (`bdq_workbench.app`) with the progress-listener interface and cancellation; parameter files; isolated single-Test runs; record-filter and dataset-view builders as library functions. | Every GUI function is available without a GUI |
| W11 (implemented) | Desktop GUI (tkinter): dataset and Use Case selection, builders, preflight grid, parameter editor, run and progress, summary. | View-model tests and a display smoke test pass in CI |
| W12 (in progress) | Java feature-parity audit against the Java README, differential ledger, documentation, spatial-data preflight, release readiness. | Parity checklist complete; release 0.x/1.0 |

Sequencing against the library: WB-A and WB-B are met. `py_bdq_qc` Step 19 and
workbench W12 are the current release-readiness steps. Workbench W5a used the
public provider API and W5b verified the real Step 18 registrations; W6
followed. W9b supplies real domain conformance for WB-C. W7 and W9 depend on
the library's providers and benchmark (Step 1c, geospatial and name steps) but
are independent of any one Test. A workbench marker that is not met blocks the
library step it names, not the workbench's own schedule.

Interim releases: 0.1 after W2, 0.2 after W4 and W5, 0.5 after W7, 1.0 after W12,
each pinned to a `py_bdq_qc` release. These are intended content milestones,
not a claim that those releases were published. Before the next requested
release, reconcile package versions, the minimum `py-bdq-qc` dependency,
actual content, and release notes; publishing is a separate explicit action.

### Progress

- **Integration-plan alignment (2026-12-28): done.** Repository write scope,
  provider policy, Step 18/W5a/W5b sequencing, early conformance comparison,
  and marker gates are aligned with `py_bdq_qc`. This documentation update does
  not mark W5a or W5b implemented; stale README status text is corrected with
  the corresponding implementation work. (W5a and W5b are now implemented.)
- **W0 (2026-12-28): done.** Package skeleton, `bdq-workbench --version`, CI
  (Python 3.10 to 3.13 plus wheel build; `py_bdq_qc` is cloned from `master`
  until it is on PyPI), and a test that the workbench imports only the public
  `bdq_qc` modules (`bdq_qc`, `bdq_qc.ffdq`, `bdq_qc.providers`, `bdq_qc.baseline`).
  The baseline pin is deferred to W3, where the RDF is first packaged.
- **W1 (2026-12-28): done.** `bdq_workbench.terms.TermResolver` (prefixed,
  IRI and bare-local-name headers to canonical `prefix:local` terms);
  `model` (`Record`, `Dataset` re-readable and lazily streamed, `RecordFilter`
  with AND/OR exact match and counts, `describe_record`); `ingest.read_delimited`
  for CSV/TSV, NUL-safe on Python 3.10 to 3.13, with per-record source line.
  Both BDQ conformance files (1151 and 199 rows, NULs intact) are read back
  exactly. Empty cells stay empty strings; short rows leave cells absent (`None`).
- **W2 (2026-12-28): done, WB-A met.** `bdq_workbench.run`: `bind_test`
  (BOUND/PARTIAL/UNBOUND from `TestInfo` and the dataset's terms, with
  diagnostics), a single-worker `execute` (record order then Test order, one
  Response per record per Test), JSON Lines output with provenance, and a
  streaming text summary. `bdq-workbench run FILE --tests ... [--param --filter
  --replay --live]`. Only SingleRecord Tests are accepted until W5. The
  installed `py_bdq_qc` then registered 25 Tests (the date, scientific name
  and georeference Tests are not yet in its master).
- **W3 (2026-12-28): done.** `bdq_workbench.policy`: `Definitions` reads Use
  Cases and Policies (`bdqffdq:hasUseCase`, `includedInPolicy`) with rdflib from
  the packaged `bdqtest.ttl` and `bdquc.ttl` (copied from tdwg/bdq at the
  `bdq_qc.baseline` commit, hashes in `data/provenance.json`, checked by a test
  against the pin) or from `--definitions` files. Use Cases are found by name,
  label or IRI in either scheme, versioned or not (as the Java resolver does).
  `build_plan` orders Tests by Policy kind then label and classifies each as
  RUNNABLE, UNIMPLEMENTED (reported `UNABLE_TO_RUN` per record), MULTIRECORD
  (W5) or UNKNOWN. Policy sizes match the RDF labels, e.g. Alien-Species 32
  validations, 2 issues, 10 amendments, 64 measures. The RDF Policies carry
  no Parameter values, so Parameters come from `--param` or the defaults. New:
  `use-cases`, `run --use-case --definitions --preflight`. Not yet compared
  against a Java run; do that in W12.
- **W4 (2026-12-28): done, WB-C machinery in place.** `run.phases` and the
  executor: per record, PRE_AMENDMENT (Validations, Issues on the original
  values), AMENDMENT (one Amendment at a time, dependency ordered, each seeing
  the earlier ones' changes on a working copy), POST_AMENDMENT (Validations and
  Issues again; reused unchanged when no Amendment changed the record).
  Ordering: B precedes A when B's Acted Upon terms are read by A and not the
  reverse; symmetric pairs keep the plan order; longer cycles warn. A later
  proposal that disagrees with an earlier change to the same term is a
  `Change(applied=False)`, never silently chosen. Outputs: `phase` on every
  Response, `--changes` JSONL, `--amended-csv`, and a summary with after-
  amendment counts. Tested with fake Amendments; the WB-C release fixture run
  needs the `py_bdq_qc` domain releases (the installed library has only the
  vocabulary Amendments).
- **W5 (2026-12-28): machinery done; WB-B open.** MultiRecord Measures (`run/measures.py`) aggregate the typed Responses of their Validation in the chosen phase (post-amendment when Amendments run, else pre; `--measure-phase` overrides). A Measure selected without its Validation produces a warning; the empty-set result is left to the library. A Measure without an implementation, or whose Validation is unable, gets `UNABLE_TO_RUN`. `--measures FILE` writes JSONL; `--report FILE` writes a Markdown (or `.txt`) human-readable report from one document model (`report.py`). Plan corrections: the "five built-in record-count Measures" of §3.7 are not among the 144 standard Measures, so basic counts are in the report overview instead; the guide §6.6.1 phase per Measure Policy is not in the RDF, hence the default above. Tests use fake Measures. WB-B stays open until `py_bdq_qc` Step 18 supplies real registrations and W5b verifies them.

## 6. Cross-project agreements

- The workbench never imports Test modules by name; discovery is by registry
  entry points.
- Anything the workbench needs that a Test's metadata does not supply (for
  example, which Test's Responses feed a Measure, or which Tests are
  Amendments that alter a given term) must be added to the generated metadata,
  not hard-coded in the workbench.
- A `py_bdq_qc` change that alters metadata the workbench reads (argument terms,
  Parameter names, defaults) is flagged in its release notes.
- Provider-dependent registrations expose required provider names through
  public metadata; the workbench uses them for preflight rather than importing
  implementation modules or discovering configuration errors during a record.
- The targeted recorded-provider fixture format is shared for development
  validation, so a fixture recorded for a library test is usable here. These
  fixtures never become an arbitrary-dataset offline evaluation mode or
  persistent response cache. Workbench integration tests own their fixtures
  and provenance rather than importing the sibling checkout's test tree.

## 7. Risks

- **Amendment ordering.** Dependencies between Amendments are only partly
  declared in the standard; start with the Java order and the guide's §6.4.2
  statement, and document any case where order changes the outcome.
- **Memory at scale.** Holding millions of records, working copies and Responses
  is large; store Responses compactly (references to a group's Response rather
  than copies) and spill to disk if a benchmark shows it is needed.
- **External services.** Rate limits and outages dominate wall time; recorded
  providers hide this in tests, so the scheduler logic needs the fault-injection
  tests, and live runs are manual canary checks.
- **GUI weight.** Keep the GUI a thin layer over `bdq_workbench.app`: every
  GUI function exists first as a facade and CLI function, so the GUI adds no
  logic that is untestable without a display.

## 8. Open questions

Resolved 2026-12-28: GUI (wanted, tkinter, W11); process pool (wanted for 1.0,
W9); Java feature parity (all features, audited at W12); human-readable report
(required, W2/W5/W6); repository (`FilteredPush/py_bdq_workbench`); providers
(targeted recordings for development validation only, cached live authorities
with ephemeral response caches for arbitrary-dataset evaluation).

- **Q1.** Which sample DwC-A datasets, other than the Java test resources, may
  be shipped as fixtures and used for the Java differential?
- **Q2.** Is the RDF export enough for the data quality report and annotations
  (guide §7.1, §7.2) in 1.0?
- **Q3.** (GUI built, W11; unverified on macOS and Windows) Is a tkinter GUI acceptable on the platforms users have (macOS,
  Windows, Linux), or should a local web interface be considered later?
- **W11b (2026-12-28): authority alignment (issue #29, PR #30; py_bdq_qc #43/PR #44).** `build_context` returns the library's unbound context (`ObservingContext`, which only wraps the library's `default_provider` for the `ServiceWatch` failure signal) when no `--replay`, `--live` or provider option is given; `--replay`/`--live`/options still build a strict bound context. Preflight is unchanged in mechanism and now flags only authorities the library lacks (message says which case). Process pool: with `--processes N` the `RoutedExecutor` keeps network-lane units on threads in the main process and sends CPU-lane units to the workers, so the provider cache and CoL spacing are single, not N. Offline tests use `default_providers_override(transport=...)`. The workbench's `name_worms.json` fixture was refreshed to the library's Step 16a copy (conformance had drifted: 0 differences again). Provenance line of reports now reads "each Test's own source authority". The earlier W5a, W9 entries below describe the superseded default binding and per-worker providers.
- **W5a (2026-12-28): done; WB-B stays open.** `run` binds `standard_context()` (cached live, no network at construction) by default; `--live NAME` restricts it to named providers, an unknown name being a configuration error. `Registry.check_providers` runs on the selected Tests before anything is read or written (also for `--preflight`), so a missing provider ends in one `bdq-workbench: ...` line and exit status 2, never a traceback. `--replay NAME=FILE` is development-only: strict (`replay_context`), no network fallback, and unreadable fixtures are clean errors; the workbench owns `tests/fixtures/gbif_vocabularies.json` (the six GBIF vocabularies the TG2 validation data needs, copied from `py_bdq_qc`). An exception escaping a Test, or a non-Response return, becomes an `ERROR` Response (no result, the exception in the comment) for that record and Test; the run continues, the summary and report list the Tests concerned, and Measures do not see those records. `main(..., provider_options=...)` passes options such as a fake `transport` to `standard_context` for tests. The four W5 tests that registered fakes for Measures the library now implements were rebuilt on a registry holding only the Validation. WB-B stays open until W5b.

- **W5b (2026-12-28): done; WB-B met.** `evaluate_measures` calls `Registry.run_measure` with `SourcedResponse(test_guid, response, record_id=<record number>)` envelopes, so the library validates the source Test and rejects duplicate records; a `ResponseCollectionError` becomes an `ERROR` result for that Measure (a binding defect, not a scientific result). Machinery fix: `--tests all` added all 144 Measures, 116 of them for Tests the library does not implement (vacuous results and 116 warnings); it now adds only Measures whose aggregated Test is implemented (28 with the 25 Tests current at W5b; a snapshot, the number grows with the library). Tests (`tests/test_real_measures.py`) run the real Measures on every row of the pinned extract `tests/fixtures/tg2_validation_extract.csv` (TG2 validation rows of the implemented Tests, one record per row, mixed Tests; widened in W6b) with strict replay of `gbif_vocabularies.json`; each count or QA result equals the value computed from the per-record Responses in the output (all nonempty, one input per record, post-amendment). Conformance (`tests/conformance.py`, also a script: `python tests/conformance.py [CSV]`, default the reference CSV in the `bdq` checkout, test skipped if absent) runs `bdq-run` (`-l` per Test, strict replay) and the workbench (one dataset per Test and Parameter setting, `--param`) over the same rows and compares by `dataID` and Label the normalized `(status, result)`: no result is the empty string, AMENDED and FILLED_IN results are canonical JSON with sorted keys, everything else the string; comments (not written by `bdq-run`), order, phase and provenance are not compared. Result at W5b: 190 of 190 equal on the extract and on the full reference CSV (a snapshot), and equal to the CSV's expected values. Two runs produce byte-identical Responses and Measures. No library defects were found; observed library behavior (not changed here): a Measure over an empty set returns COMPLETE or 0 (the pending TG2 decision), and the lenient QA rule treats `INTERNAL_PREREQUISITES_NOT_MET` as acceptable. Scope of WB-B at W5b: the 25 Tests then implemented and their 28 Measures; Measures of unimplemented Tests report `UNABLE_TO_RUN` only when their Validation is selected and unable, and otherwise follow the library's empty-set result with a warning.

- **W6 (2026-12-28): implemented.** `reporting/` renders the one run summary as HTML (inline CSS and SVG charts: outcomes per Test before and after amendment, changes per Amendment, count Measures; no scripts, no network), RDF (Turtle or JSON-LD; PROV activity, Use Case, `bdqtest` Tests with `bdqffdq` classes and version IRIs, outcome counts per phase, Measure results; no blank nodes, sorted output, deterministic UUIDv5 node IRIs) and XLSX (optional `xlsx` extra; write-only streaming, row cap 100,000, text cells never formulas). Synthetic-data markers follow the Java detector (`model/markers.py`) and head every report and the text summary. The provenance footer adds the input name and SHA-256 and the provider configuration to the versions and date. `--report-date` makes all formats byte-identical across runs and hash seeds (tested, and checked on the full TG2 validation CSV with strict replay). Plan corrections and deviations: `rdflib` stays a core dependency (the packaged baseline is RDF), so only `openpyxl` is an extra; the XLSX has sheets per Response kind and an `Unresolved` sheet in place of the companion file for unresolved and multi-record responses, and `Initial Values`/`Final Values` come from the data files rather than relational views (resolved in W7); the RDF holds per-phase outcome counts, not one node per Response (the JSON Lines are the response stream); the `matplotlib` `plots` extra and the Java input-view diagram are not needed for the SVG charts and are left to a later step if wanted; the Markdown and text reports now put provenance at the end, list amendments by Test and a capped (100) list of records needing attention; empty Information Elements and pre/post difference tables are not yet reported. CI installs the `xlsx` extra through `dev`, and a `core` job runs without extras, so XLSX tests skip there.

- **W6a (2026-12-28): per-record counting Measures (issue #13).** `py_bdq_qc` Step 4 registered the four SingleRecord counting Measures, so `--tests all` ran them like record Tests with no input and every count was 0 (seven conformance differences from `bdq-run`, e.g. dataID 1320: 0 against 2). `run/execute.py` now separates them (`is_counting`, `counting_items`; `split_items` leaves them out of the checks), runs them per record after each phase's Tests with that record's typed Responses (see §3.7), and `bind_test` treats their Response input as always bound. Summary, Markdown/text/HTML report, XLSX and RDF keep them apart from MultiRecord Measures. Conformance: the data's simulated Response lists are fed to the library Measure with `parse_response_list` (the workbench cannot reproduce a simulated list; the rows are documented as excluded from the workbench run in `tests/conformance.py`), and the reference CSV matches again. `tests/test_counting_measures.py` runs all Tests on the extract and checks every record's counts for each phase against the Responses written by the same run, a selection of one Test (only it counted), the Measure alone (0), and the report and XLSX placement.

- **W6b (2026-12-28): robust to a growing library.** `py_bdq_qc` Step 5 implemented nine more TIME Tests (39 SingleRecord Tests with the counting Measures, 46 MultiRecord Measures of implemented Tests). Tests no longer hard-code the 25 Tests, 28 Measures or 190 records: expected counts come from the registry (`implemented_measures()`), the pinned extract's row count, and the Responses of the same run. The pinned extract `tests/fixtures/tg2_validation_extract.csv` was widened with up to four rows (distinct outcomes) per newly implemented Test, taken unchanged from the reference CSV, and with the columns those Tests read; it must be widened the same way when the library implements further Tests (conformance on the reference CSV already covers them). The preflight test derives the Measures whose Test is still unimplemented from the plan instead of naming one. The figures in the W2 and W5b entries are snapshots, not invariants.

- **W7 (2026-12-28): implemented; WB-D met.** `ingest/` reads Darwin Core Archives (`meta.xml`, one core and extensions, zip, zip with a top folder, or directory; no `meta.xml` reads the one conventional data file) and Data Packages (`datapackage.json` as directory, zip or file; Frictionless v1 and v2 dialects inline or by path, schemas, primary and foreign keys, multi-file resources), all values strings, with safe container handling (no DOCTYPE or entities in `meta.xml`, no paths leaving the dataset, size-capped reads, zip streams closed). Tables get a row type, relationships are declared (`coreid`, foreign keys) or inferred from identifier columns, and a `Schema` fingerprint guards saved views. `relational.py` builds a `View` (grain table, joins with policies, term mappings; YAML `bdq_dataset_view: 1`) and a streaming `Dataset`: joined tables are indexed in memory, the grain is streamed, and each record keeps `origins` (source file and line per joined term) and `related`. Policies: `error`, `first`, `last`, `aggregate`, `reject`, `expand`; the plan's "error, expand, first/last" gains `aggregate` and `reject` from the Java workbench. CLI: `run --table/--view/--auto-view/--join-policy/--save-view`, `inspect [--counts]`, `suggest-view`. Reports: a "Dataset view" overview row, XLSX Initial Values with `Source` and `Joined rows`, input hash for directories. Deviations and limits: only direct one-hop relationships are joined; at most one `expand` table, and `expand` produces one record per related row without rolling Responses up to the grain record; a record with several related rows needs an explicit policy in `suggest-view` (`error`) while `--auto-view` defaults to `first`; remote schemas and resources and inline data are skipped with a note; a `commentChar` line inside a quoted multi-line field is dropped; `default` in `meta.xml` applies only to fields without an index; the default read without a view is the grain table alone, with a note. Final Values still come from the amended working copy of the joined view, written only when Amendments run. Tests (`tests/archives.py`, `test_ingest_archives.py`, `test_ingest_cli.py`) build small synthetic archives and packages in `tmp_path` (no binaries committed) and run offline.

  **WB-D evidence (live run, 2026-12-28).** Dataset: "Dataset of desmids in Dutch moorland pools: 1916 - ..." (GBIF dataset `ebee82fb-bd9c-49b6-938b-6250164aa7d9`, NLBIF IPT `archive.do?r=desmids_dutch_moorland_pools`; event core plus occurrence extension; zip SHA-256 `405f0190222e2e282bfe36838f7aa0f3ce1625eaeb26acec34fcd6abac82e98a`; not committed). `bdq-workbench run ... --auto-view --tests all` with the default cached live providers (no `--replay`): 4,800 occurrence records joined to their events (0 without an event, 0 with several), 331,200 Responses, exit status 0, about 87 s. A spy on `urllib.request.urlopen` showed exactly one authority request, `https://api.gbif.org/v1/vocabularies/OccurrenceStatus/concepts?limit=1000&offset=0` answered 200, shared by all records; `VALIDATION_OCCURRENCESTATUS_STANDARD` gave COMPLIANT for 4,800 and `VALIDATION_EVENTDATE_NOTEMPTY` COMPLIANT for 4,800 from the joined event column. HTML, XLSX, RDF, Measures and summary were written. A first, smaller run on the butterflies archive of the Italian IPT made no authority request (its Tests use no GBIF vocabulary), which is why the desmids dataset is the evidence. Offline tests do not need the network; the live run is a manual canary and is not in CI.

- **W7a (2026-12-28): robust to `py_bdq_qc` Step 7.** The library's `MEASURE_EVENTDATE_DURATIONINSECONDS` is a SingleRecord Measure that reads `dwc:eventDate`, not Responses. The workbench (and `tests/conformance.py`) took every SingleRecord Measure for a counting Measure, so the conformance run tried to parse event dates as simulated Response lists (`ValueError`), and a run would have fed it Responses instead of data. `run.binding.is_counting_measure` now requires an Acted Upon `bdqval:All...TestsRunOnSingleRecord` term; other SingleRecord Measures bind and run like Tests. The pinned extract gained up to four rows per new Step 7 Test (Amendments for day, month and eventDate, EVENTDATE_INRANGE and _STANDARD, the duration Measure). Conformance on the reference CSV: 407 Responses compared, 0 differences; no library defects found.

- **W11 (2026-12-28): implemented (issue #27, PR #28).** `bdq_workbench.gui`: `viewmodels.py` (no tkinter import; tested everywhere) and `window.py` (ttk widgets). View-models: `SessionModel` (dataset, grain, view and filter builders, Use Case and Test choice, output paths, builds the facade `RunRequest`; a view in use is saved as `<stem>-bdq-view.yaml` next to the outputs), `PreflightModel` (grid rows, include/leave out, unresolved Tests, reuse of the prepared run only when nothing is left out), `ParameterModel` (table, edit, load/save, unknown terms), `Task` (worker thread; the listener puts events on a `queue.Queue`; the UI thread polls it with `after`, so no widget is touched off-thread; `CancellationToken` for Cancel; failures become messages), `ProgressState`, `SummaryModel` (outputs, report opening through an injectable opener), `IsolatedModel`. Window: tabs Dataset (file, archive, folder or package; grain; table outline), Tests (Use Case plus optional Test list), Record filters (common values, count), Dataset view (joins and policies, suggest, relation counts, preview, save/load), Parameters, Preflight and run (grid, per-Test include, run one Test alone for N records, stage list, progress bar, counters, log, Cancel), Results (summary, files written, open report/folder). Reports: HTML, Markdown or text (chosen), optional XLSX and amended CSV. Entry points: `bdq-workbench-gui` and `bdq-workbench gui [DATASET]`; without tkinter or a display they print a clean message and exit 2; `bdq_workbench.cli` and the package import without tkinter (tested). CI: new `gui` job runs `tests/test_gui_display.py` under `xvfb-run` and fails if any test was skipped; locally the same tests drive the real window in a virtual display. Decisions: a single CSV/TSV has no schema, so it has no grain or view; the preflight request never leaves Tests out, so the grid shows every Test; "Leave out Tests with no data" (default on, as the Java default) applies at run time.
  **Gaps against the Java GUI, for W12.** (1) No in-GUI charts or workflow visualization (Java: dumbbell, scatter, histogram panels); the HTML report has the charts and opens in the browser. (2) No "Show Test Results" for a finished run's Responses; only the isolated run lists Responses. (3) No method selection per Test (the registry has one implementation per Test). (4) No Test-definitions file picker (Use Case/Policy file only). (5) Advanced run options absent: processes, network limits, retries, lanes, replay/live providers, measure phase, report date. (6) No "requested terms" tab; the view mapping of single terms (add/remove mapping) is only through suggest/join. (7) Cancel is checked between chunks, so it can lag on slow services. (8) Progress has no total without filters. (9) No saved GUI settings between sessions. (10) Look not checked on macOS or Windows (Q3).
- **W11a (2026-12-28): CI follows library master (Step 15).** `py_bdq_qc` master registered the Getty TGN provider (`getty-tgn`) for the four country/state Tests; the provider-coverage and wide-extract tests failed. `tests/fixtures/getty_tgn.json` is now a byte-identical copy (SHA-256 and library commit in `PROVENANCE.md`) replayed as `getty-tgn` by `tests/conformance.py`: 1,068 Responses compared, 0 differences. `test_policy.py::test_cli_preflight_does_not_write` no longer assumes Alien-Species has Tests the library lacks: it picks a Use Case from the registry whose Measures cannot run and skips if none remain. The fixtures are now six files.
- **W10 (2026-12-28): implemented (issue #25).** `bdq_workbench.app` (no GUI imports; a test checks `tkinter` stays unloaded): `Workbench.prepare/preflight/run/run_isolated` over a `RunRequest` that mirrors the CLI options; `ProgressListener` (phase started/finished, `records_done`, `filtered`, `note`, `warning`, `finished`), `RecordingListener`, `CancellationToken` and `WorkbenchError`. Cancellation is checked between chunks (500 records, or 2000 with threads) and between records in the per-record run; the pipeline generator is closed so worker pools shut down; a cancelled run returns `cancelled=True` with partial outputs and writes no reports. Parameter files (`parameters.py`: YAML `bdq_parameters: 1`, `parameter_table`, `unknown_parameters`). Builders: `FilterBuilder`, `distinct_values`, `ViewBuilder` (grain, joins, policies, mappings, suggest, flattened `preview`, save/load, problems), `schema_outline`. Isolated runs (`run_isolated`, optional `limit`) keep Responses in memory; counting Measures and MultiRecord Measures are refused. The CLI is now a thin layer: the run orchestration moved from `cli.py` to `app/workbench.py` with the same option semantics and stderr lines (`note:`, `warning:`, `filters kept`, progress); `main`'s signature is unchanged. New CLI for GUI parity: `run --parameters FILE --exclude LABEL --skip-unbound`, `parameters`, `run-test`. Gates: ruff, mypy, pytest (`tests/test_app.py`), conformance 0 differences. Not done: cancelling inside a chunk, and a total record count for progress without filters (the listener gets `total` only when filters were applied).
- **W9b (2026-12-28): NAME and SPACE conformance, five replayed providers (issue #23); WB-C met for TIME, NAME and SPACE.** *Fixtures:* `tests/fixtures/` holds byte-identical copies of the library's `gbif_vocabularies.json`, `gbif_rank_vocabulary.json`, `name_catalogue_of_life.json` (ChecklistBank 3LR), `name_worms.json` and `name_irmng.json`, with the library commit, recording method, refresh procedure and SHA-256 of each in `tests/fixtures/PROVENANCE.md`; a test checks the hashes. The library is only read. *Data:* `tg2_validation_wide.csv` pins the whole TG2 reference (1,151 rows, 110 Tests; the 237-row extract stays for the earlier tests). *Conformance (`tests/conformance.py`, `tests/test_conformance.py`):* `compare` replays all five providers on both tools (strict) and matches Responses by dataID and label; the SingleRecord counting Measures use the library on the row's simulated list as before. Domains come from the Acted Upon terms (the library records none): NAME (taxon, rank, ids, authorship, classification terms) and SPACE (country, coordinates, uncertainty, depth, elevation, datum, locality). Test counts derive from the registry, so a library that registers more Tests widens the comparison without editing the tests; a Test whose provider is not among the five fails the provider-coverage check. Against `py_bdq_qc` master `28cd576` (Step 13b; 239 labels, 95 SingleRecord incl. 4 counting Measures, every one with TG2 rows): 22 NAME and 20 SPACE Tests (SPACE presence, range and numeric Tests of 13a plus the country code and geodetic datum Tests of 13b), 258 NAME and 193 SPACE rows, **985 Responses compared on the full reference, 0 differences** in about 10 s. `python tests/conformance.py [CSV]` runs it. The library's 144 MultiRecord labels are not part of this comparison (W5b covers them). Library features not yet in `py_bdq_qc` master (Step 14 in progress there) are outside this check. *Note on the environment:* `/tmp/v6` resolved `bdq_qc` to another working tree (`py_bdq_qc`, branch `step-14-verbatim`, uncommitted files); the gates here ran with `PYTHONPATH=/tmp/qcmaster/src` so that the master clone was the library under test.

  **Live NAME run (non-gating evidence, 2026-12-28).** Dataset: 200 real GBIF occurrence records, preserved specimens from Australia (100 Aves, 100 Mammalia; 52 distinct names), sampled by `scripts/live_evidence.py --fetch` through the public GBIF API; record licences vary, so the file is not stored (it is not synthetic). `bdq-workbench run --tests all --workers 4` with the default cached-live context: 95 Tests, 33,200 Responses, 3,209 Test calls (434 on the network lane, 31,800 answered from the memo), exit 0, 250.9 s, identical output in a second run (byte for byte). The harness counts at the provider boundary: 726 provider calls became **254 HTTP requests, 0 duplicates** (cache plus single-flight; 4 concurrent callers at most): 251 to `api.checklistbank.org`, 2 to `api.gbif.org`, 1 to `rs.gbif.org`; all 200; latency median 0.33 s, p95 0.34 s, max 0.46 s; no warnings, no retries, no breaker activity. *Throttling:* the Catalogue of Life provider paces itself to one request a second (min gap 1.00 s, median 1.00 s), so the run is bound by that pacing (251 requests, about 250 s), not by the workers; more workers or processes would not shorten it (each process has its own pacing and cache, so processes would multiply the request rate). Results: `VALIDATION_SCIENTIFICNAME_FOUND` 175 COMPLIANT and 25 NOT_COMPLIANT (GBIF names carry authorship, e.g. "Name (Author, year)", so the exact-name search finds nothing: a data observation, not a fault), `VALIDATION_TAXON_UNAMBIGUOUS` 189/11, `VALIDATION_CLASSIFICATION_CONSISTENT` 184/16, kingdom to family `_FOUND` Tests all COMPLIANT, `AMENDMENT_SCIENTIFICNAMEID_FROM_TAXON` 179 FILLED_IN and 21 NOT_AMENDED, `VALIDATION_TAXONRANK_STANDARD` 200 NOT_COMPLIANT (upper-case ranks), fixed by `AMENDMENT_TAXONRANK_STANDARDIZED` (200 AMENDED; 200 COMPLIANT after amendment); no EXTERNAL_PREREQUISITES_NOT_MET. WoRMS and IRMNG were not used (no `bdqval:sourceAuthority` set), and the live run did not exercise them. *Outage probe* (a transport answering 503 for every request, 10 records, three NAME Tests, 2 workers): all 30 Responses EXTERNAL_PREREQUISITES_NOT_MET (never NOT_COMPLIANT), 15 transport calls, 63 s: the retries and the circuit breaker bounded the traffic. Limits of the evidence: one dataset of two classes in one country, one run, no 429 observed, no run through `--processes`, no large dataset (at one request a second the pacing, not the workbench, bounds a name run by the number of distinct names).

  **WB-C status.** TIME, NAME and SPACE (13a presence, range and numeric Tests; 13b country code and datum) are all registered Tests the library has implemented for these domains, and the workbench equals `bdq-run` on all of their TG2 rows with replayed authorities (0 differences; Amendment Tests included, compared as proposed outcomes per row). *Still open for WB-C:* the deterministic multi-Test run over a domain's fixtures with Amendment application (W4 machinery: phases, conflicts, PRE and POST) was exercised on the TG2 extract and on the live dataset (1,369 changes applied in 200 records, 0 conflicts), not against recorded Java workbench outputs for the NAME domain; later library domains (verbatim, 14 onward) extend the same comparison.

- **W9a (2026-12-30): pipeline throughput and bounded memory (issue #21); WB-E met.** *Profile first* (cProfile, 20k records, serial dedup, 62 Tests, about 105 Responses per record; profiler-inflated seconds): JSON serialization of response lines about 24, `Registry.run_test` re-inspecting the Test signature on every call (`info()` twice per call, about 215k `inspect` signature builds) about 25 of the 48 in the call path, the library's counting Measures (`counted_responses` validating every Response list) about 31, building `RecordResponse` objects 16, `RunSummary.add` 9.5, `Runner._key` 8, `scan_markers` 3. Not the Test calls. *Changes* (all in the workbench): `run/pipeline.py`, a chunk pipeline that per distinct tuple pre-renders a Response's JSON fragment once (a line is a per-record head plus a cached tail), calls Tests directly (`FastTest`, falling back to `run_test` for unknown Parameters), memoizes counting Measures per vector of Response states, and returns per chunk the text of the lines, the changes and amended-CSV rows, a mergeable `SummaryPart` and the Measure inputs; `stream()` runs chunks of 500 records on a process pool (window of 3 x processes chunks in flight) and assembles them in input order, so the output is deterministic. Worker processes carry the Test calls, counting Measures and serialization; the main process only writes and merges. Used when no selected Test is on the network lane (`Scheduling.local`, set for `--replay` without `--live`); live providers keep the Runner/dispatcher path (retries, breaker, throttling) with the new pipeline in-process. The legacy per-record path (`--no-dedup`, one worker, `execute()`) is kept as the reference the tests compare with. *Streaming Measures:* `MeasureAccumulator` keeps one typed Response per distinct (status, result) per Test with its count, so memory does not grow with the records; it calls the library's `Registry.run_measure` on those, replacing the result with the full COMPLIANT count for the `count_compliant` rule. A Measure with a rule it does not know keeps every Response and goes through the library unchanged (slower and larger, never wrong). `tests/test_streaming_measures.py` checks it equals `evaluate_measures` (library `run_measure` over all Responses) for every library MultiRecord Measure with random mixes, both paths. Existing equivalence tests (`test_parallel`, `test_schedule`) pass on the new path: summary, Measures, report, RDF, amended CSV and changes are byte-identical to the legacy path on the TG2 extract. Tests and the benchmark now select the Tests the pinned fixture covers (`gbif-vocabularies` only) because the library grew Tests that need other providers (the 62-Test workload, 45 in W9). *Benchmark* (4 cores, 15 GB RAM, Linux, replayed vocabularies, 20% varied, 62 Tests, about 105 lines per record; peak is the largest process): 100,000 records: dedup serial 119.7 s (835 rec/s, 555 MB; W9: 313 rec/s on 45 Tests), +4 threads 223.0 s (0.54x), +2 processes 71.7 s (1.67x, 438 MB), +4 processes 55.4 s (1,805 rec/s, 2.16x, 318 MB); per record (3,000 records) 65 rec/s, dedup 9.8x faster than per record; hashes identical in all. 1,000,000 records (137,000,331 lines, hash piped not stored): serial dedup 1,383 s (723 rec/s, peak 678 MB), 4 processes 656.5 s (1,523 rec/s, 2.11x, peak 624 MB), hashes identical (`264fb1b623`). Memory is bounded, not constant: serial peak grew from 555 MB at 100k to 678 MB at 1M (ten times the records), until the memo caps. **WB-E verdict: met** (parallel and distinct-tuple-deduplicated execution at 1M records, throughput and memory recorded, responses identical to sequential, multi-process speedup demonstrated). Limits: speedup is 2.1x on 4 cores, as the main process still receives, hashes or writes and merges every line (137M lines at 1M records) and each worker has its own memo; threads still do not help (GIL). The counting Measures still go through the library (about a third of the remaining time). *Request for `py_bdq_qc` (not blocking):* an incremental aggregation API for MultiRecord Measures (an aggregator object, or `run_measure` accepting `(response, count)` pairs), and a way to call a Test without re-inspecting its signature (cached `info()`/bound callable), and a counting-Measure entry point that takes state counts instead of a Response list; the workbench's streaming and memoization would then use them instead of reproducing the rules of `multirecord_measures()`.

- **W9 (2026-12-29): implemented, WB-E NOT met (issue #19).** `run/dispatch.py` (`Dispatcher`, `Unit`, picklable `RegistryFactory`; each worker process builds its own `standard_context`/`replay_context`, no shared state, provider caches ephemeral per process), `run/resilience.py` (`RetryPolicy` with exponential backoff and jitter, adaptive `Lane` limits halved on failure and +1 per success, circuit breaker with doubling cooldown, half-open probe, abandoned lanes answering `EXTERNAL_PREREQUISITES_NOT_MET`; `RunStats`), `run/progress.py`, `run/schedule.py` (`Scheduling`; CPU lane for Tests without providers, network lane otherwise; PRE-to-POST reuse via the memo). CLI: `--processes N`, `--start-method`, `--network-limit`, `--retries`, `--retry-delay`, `--lane`, `--progress`. Deterministic result assembly: workers only fill the memo, the Responses are built in record/Test order as before. Only transient `ServiceUnavailable` is retried; deterministic failures and config errors never are. `tests/test_parallel.py` (about 11 s): SHA-256 of all outputs identical for serial, dedup, threads and processes (spawn with dedup, fork without) on the TG2 extract; fault injection (flaky and dead providers, breaker, lane abandonment) with a fake clock. Benchmark `scripts/scale_benchmark.py` (100,000 synthetic records, 20% varied, 45 SingleRecord Tests, replayed vocabularies, 4 cores, 8.7M output lines, hashes identical in all configurations): first 3,000 records per record 33.9 s (89 rec/s) vs dedup 11.8 s (255 rec/s, 2.9x); all 100k: dedup serial 319.7 s (313 rec/s, peak 603 MB), +4 threads 344.9 s (0.93x), +2 processes 370.1 s (0.86x, 644 MB), +4 processes 396.8 s (0.81x, 643 MB); per record would take about 1,130 s (dedup about 3.5x). Processes did not speed up this workload: a Test call costs about 0.08 ms, so the serial per-record pipeline in the main process (counting Measures, JSON output, summary, `registry.info`, 3-5 ms per record) dominates and IPC outweighs the gain; a CPU-bound demo (`--cpu-ms 1`, 1,500 records) also showed no gain (serial 31.6 s, 4 threads 32.8 s, 4 processes 35.1 s), so that path is not yet shown to scale. **WB-E verdict: parallel equals sequential is demonstrated; the scale benchmark criterion is not satisfied.** Missing: a 1M-record run (not run; extrapolated about 6 GB), bounded memory (MultiRecord Measures need all typed Responses, so memory grows linearly), and a demonstrated multi-process speedup (needs the per-record pipeline offloaded or batched in workers).
- **W8 (2026-12-28): implemented (issue #17).** `run/schedule.py`: `Runner` memoizes each SingleRecord Test call per (guid, Parameters, tuple of the declared Acted Upon and Consulted values), so a Test runs once per distinct tuple in every phase; `--no-dedup` keys by record number. With `--workers N > 1` a chunk of 2000 records is *prepared* on a `ThreadPoolExecutor` (PRE checks, then each Amendment in order on the simulated working copies, then POST checks for touched records), distinct tuples dispatched round-robin across Tests, and the unchanged `process_record` loop then builds the Responses from the memo, running anything missing inline: a wrong guess at what to prepare costs time, never correctness, and output order depends only on record and Test order. Exceptions are isolated in the call (`Failure` becomes an `ERROR` Response). Counting Measures are not deduplicated. Not yet done (W9): resource lanes, throttling, retries, process pool, PRE-to-POST reuse beyond the memo, run statistics. `tests/test_schedule.py` compares the SHA-256 of every output (responses, changes, amended CSV, Measures, summary, report, RDF) for serial, dedup, threads and threads without dedup on the TG2 extract and a repeated synthetic dataset, and call counts and chunk sizes on fake Tests. Benchmark (`scripts/benchmark.py`, 45 SingleRecord Tests, replayed vocabularies; Responses identical in every configuration): TG2 extract (237 records) per record 1.43 s, dedup 0.37 s (3.9x); extract repeated 8x (1896 records) 12.75 s, dedup 1.50 s (8.5x); 4 threads alone 1.0x (CPU-bound, GIL). With 2 ms simulated latency per call and 8 threads: extract 40.2 s per record, dedup 1.67 s (24x), threads 4.2 s (9.5x), both 0.44 s (92x). Also: non-counting SingleRecord Measures (`MEASURE_EVENTDATE_DURATIONINSECONDS`) are tabulated like Tests (by status) in the summary, report, XLSX and RDF; only counting Measures (`is_counting_measure`) appear as per-record count distributions.

- **W12 re-benchmark and release readiness (2026-12-30): complete; version 1.0.0.** `scripts/scale_benchmark.py --records 100000` against `py_bdq_qc` 1.0.0 after the W11b routing (4 cores, replayed vocabularies, 20% varied; about 155 lines per record, more than the W9a workload because the library registers more Tests): first 3,000 records per record 70.6 s (42 rec/s) vs dedup 8.3 s (364 rec/s, 8.6x); all 100,000: dedup serial 196.3 s (509 rec/s, peak 634 MB), +4 threads 295.1 s (0.67x), +2 processes 99.5 s (1.97x, 532 MB), +4 processes 90.3 s (1,107 rec/s, 2.17x, 472 MB); output hashes identical in every configuration. The process pool still gives about 2.2x on 4 cores; the 1,000,000-record run of W9a was not repeated. The Java differential on `scripts/differential/small_dwc.zip` was rerun against the current Java libraries (see `scripts/differential/README.md`). The dependency is `py-bdq-qc[geo]>=1.0.0`.
- **W12 (2026-12-28): documentation and spatial-data preflight implemented.** The README status covers W0-W11b and gives explicit `bdq-qc-data fetch/status` setup. The workbench now depends on `py-bdq-qc[geo]`, so Shapely and pyproj are installed automatically; the 55 MB local shapefiles remain an explicit fetch, not an installation-time download. `Workbench.prepare` calls the library's public `Registry.check_datasets()` for the selected Tests and raises a clean, actionable `WorkbenchError` before writing output when Shapely or a required dataset is absent. Test labels are not hard-coded: requirements come from `TestInfo.datasets`. CI caches and fetches the spatial data. Live evidence from the companion library confirms that fetching these data resolved all 31 spatial validation failures; the remaining 9 were AnnoSys outages.

- **W12 parity audit (2026-12-29): complete.** The checklist confirms CSV/TSV, DwC-A and Data Package ingest; relational views; Use Case/Policy selection; PRE/AMENDMENT/POST execution; Amendment ordering and conflicts; SingleRecord and MultiRecord Measures; text, Markdown, HTML, RDF and XLSX reports; the application facade and GUI; distinct-tuple deduplication; deterministic serial, thread and process execution; bounded-memory streaming; provider resilience; and actionable provider/dataset preflight. Nine workbench-owned replay fixtures now cover every provider used by a SingleRecord Test, including the three annotation providers. `oa:hasTarget` resolves as a data term, so annotation conformance runs through the workbench rather than failing on a missing input. The offline policy run no longer assumes unimplemented Tests or contacts AnnoSys.
  **Java differential:** `scripts/differential/compare.py` rejects duplicate Response keys and compares normalized `(status, result)` tuples. `scripts/differential/README.md` records the result and its scope: 910 SingleRecord Responses on each side, 900 equal and 10 explained upstream Java discrepancies. In those ten, Java fills `dwc:countryCode` but evaluates two later Amendments against the original empty value; Python correctly uses the amended working copy. No keys are missing and no external-unavailable Responses are hidden. This also supplies the recorded Java workbench Amendment-output comparison left open by WB-C/W9b.
  **Accepted differences and follow-ups:** GUI-only embedded charts/workflow visualization, finished-run response viewing, advanced run controls, a requested-terms editor and a Test-definitions picker remain follow-ups; equivalent CLI, isolated-run or HTML-report capabilities are documented. Per-Test method selection is inapplicable with one registered implementation per Test. Saved GUI settings, cancellation within a chunk, an unfiltered progress total, empty-Information-Element and pre/post-difference report tables, and optional matplotlib/Java-style diagrams are also follow-ups. macOS and Windows GUI appearance is unverified; CI verifies tkinter under Xvfb on Linux. Q1 is resolved by shipping the project-owned synthetic `small_dwc` fixtures. Q2 is resolved for this release by the RDF run summary plus the complete JSONL response stream; per-response RDF annotation nodes are not required. Q3 retains tkinter, with cross-platform appearance checks deferred. None of these follow-ups changes the validated execution or reporting contract.
