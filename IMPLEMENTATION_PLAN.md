# py_bdq_workbench implementation plan

Status: accepted 2026-12-28; work begins with steps W0 to W5 (marker WB-B).
Repository: https://github.com/FilteredPush/py_bdq_workbench (distribution
`py-bdq-workbench`, import name `bdq_workbench`).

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
5. Make runs reproducible: record the baseline, library versions, parameters
   and provider responses used.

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
workbench error path. The workbench handles `ConfigurationError` itself, because
it means the workbench built the `Context` wrongly.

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
    measures/    MultiRecord input assembly and built-in count Measures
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

1. collects the Responses of the relevant SingleRecord Test per Measure, in the
   phase the Measure's Policy names (pre- or post-Amendment, guide §6.6.1);
2. passes them to the registered Measure with `SourcedResponse`/typed lists,
   never as strings;
3. reports Measure results per Use Case, along with the five built-in
   record-count Measures defined by the standard.

The empty-set question (a Measure selected without its Validation) follows the
TG2 decision recorded in `py_bdq_qc` Step 18; until then the workbench surfaces
the situation as a warning and does not invent an answer.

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
  Parameters in force, provider mode (live or recorded), run settings.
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
retries, output directory, formats, `--replay NAME=FILE` and `--live NAME` for
providers (the same flags as `bdq-run`, so recorded fixtures are shared), and a
`--dry-run`/`--preflight` mode that stops after binding and prints the
diagnostics (the CLI form of the Java preflight grid). Configuration comes from
a YAML file, overridden by the environment, overridden by flags; the effective
configuration is written to the run's provenance. Entry-point discovery of
installed implementation packages through the `bdq.tests` group is the default,
with an explicit module list for restricted runs.

## 4. Testing

- **Unit:** ingest edge cases (NUL bytes, quoting, missing `meta.xml` pieces),
  term resolution, binding diagnostics, group partitioning, Amendment ordering and
  conflicts, lane and circuit behavior with a fake clock, retry policy, each
  report writer.
- **Determinism and parallel equivalence:** sequential versus threads versus
  processes, dedup on versus off, on the same data; fault injection (a provider that
  fails or hangs part-way) proving each failure becomes a Response and never
  loses a record.
- **Conformance replay:** treat the BDQ conformance CSV files as input datasets,
  run each Test through the workbench rather than the `py_bdq_qc` runner, and
  require the same Responses. This proves binding by metadata.
- **Differential against the Java workbench:** the same DwC-A and Use Case run
  through both, comparing the normalized response stream and the Measures, with
  differences recorded in a ledger (moving external authorities, known Java
  discrepancies). Java is the canary for live service drift.
- **Property test:** varying a record field that no selected Test declares never
  changes any Response (guards the declared Information Elements and
  deduplication).
- **Scale and soak:** a benchmark generating 1,000,000 records at realistic
  repetition against recorded providers; record throughput and memory; later changes
  must not regress it unexplained.
- All tests run offline by default against recorded provider responses, like
  `py_bdq_qc`. CI covers Python 3.10 to 3.13 and a package build.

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
| W5 | MultiRecord input assembly and Measures (Use Case/Policy selection, QA/QC aggregation of recorded Responses through the library's Measure registrations, built-in counts); the plain-text and Markdown human-readable report. | **WB-B** (needed by `py_bdq_qc` Step 18) |
| W6 | Remaining reports: RDF, XLSX, HTML with charts; synthetic-data markers; provenance footer. | Reports reproducible byte for byte from a run summary |
| W7 | DwC-A and Data Package ingest, relational views and join policies; view suggestion. | **WB-D** (real-world relational input with recorded providers) |
| W8 | Distinct-tuple deduplication, then the thread scheduler with fair dispatch. | Equivalent to per-record runs |
| W9 | Resource lanes, adaptive throttling, circuit breaker, retries, PRE-to-POST reuse, run statistics, process pool (required for 1.0); fault injection. | **WB-E** with `py_bdq_qc` Step 19: scale benchmark, parallel equals sequential |
| W10 | Application facade (`bdq_workbench.app`) with the progress-listener interface and cancellation; parameter files; isolated single-Test runs; record-filter and dataset-view builders as library functions. | Every GUI function is available without a GUI |
| W11 | Desktop GUI (tkinter): dataset and Use Case selection, builders, preflight grid, parameter editor, run and progress, summary. | View-model tests and a display smoke test pass in CI |
| W12 | Java feature-parity audit against the Java README, differential ledger, documentation, release readiness. | Parity checklist complete; release 0.x/1.0 |

Sequencing against the library: W0 to W2 can start now; Step 1b's gate needs
WB-A. W3 to W6 proceed during the library's OTHER and TIME steps, so each
domain release (WB-C) is exercised as it appears. W7 and W9 depend on the
library's providers and benchmark (Step 1c, geospatial and name steps) but are
independent of any one Test. A workbench marker that is not met blocks the
library step it names, not the workbench's own schedule.

Interim releases: 0.1 after W2, 0.2 after W4 and W5, 0.5 after W7, 1.0 after W12,
each pinned to a `py_bdq_qc` release.

### Progress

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
  installed `py_bdq_qc` currently registers 25 Tests (the date, scientific name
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
- **W5 (WB-B), done:** MultiRecord Measures (`run/measures.py`) aggregate the typed Responses of their Validation in the chosen phase (post-amendment when Amendments run, else pre; `--measure-phase` overrides). A Measure selected without its Validation produces a warning; the empty-set result is left to the library. A Measure without an implementation, or whose Validation is unable, gets `UNABLE_TO_RUN`. `--measures FILE` writes JSONL; `--report FILE` writes a Markdown (or `.txt`) human-readable report from one document model (`report.py`). Plan corrections: the "five built-in record-count Measures" of §3.7 are not among the 144 standard Measures, so basic counts are in the report overview instead; the guide §6.6.1 phase per Measure Policy is not in the RDF, hence the default above. WB-B is met pending py_bdq_qc Step 18 (generic MultiRecord Measures); tests use fake Measures.

## 6. Cross-project agreements

- The workbench never imports Test modules by name; discovery is by registry
  entry points.
- Anything the workbench needs that a Test's metadata does not supply (for
  example, which Test's Responses feed a Measure, or which Tests are
  Amendments that alter a given term) must be added to the generated metadata,
  not hard-coded in the workbench.
- A `py_bdq_qc` change that alters metadata the workbench reads (argument terms,
  Parameter names, defaults) is flagged in its release notes.
- The recorded-provider fixture format is shared, so a fixture recorded for a
  library test is usable here.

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
(required, W2/W5/W6); repository (`FilteredPush/py_bdq_workbench`).

- **Q1.** Which sample DwC-A datasets, other than the Java test resources, may
  be shipped as fixtures and used for the Java differential?
- **Q2.** Is the RDF export enough for the data quality report and annotations
  (guide §7.1, §7.2) in 1.0?
- **Q3.** Is a tkinter GUI acceptable on the platforms users have (macOS,
  Windows, Linux), or should a local web interface be considered later?
