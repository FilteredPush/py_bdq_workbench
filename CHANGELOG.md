# Release notes

## 1.0.0

The first stable release.

- Runs all 254 Tests of the BDQ standard through `py_bdq_qc` 1.0.0 (the new
  minimum): Use Case and Policy selection, PRE-amendment, amendment and
  POST-amendment phases, MultiRecord Measures aggregated from typed Responses,
  text, Markdown, HTML, RDF and XLSX reports, the application facade and the
  desktop GUI.
- Parallel and distinct-tuple-deduplicated execution with output identical to
  the serial run. 100,000 records run in 90 s on 4 processes (2.2 times the
  serial deduplicated run), peak memory under 650 MB.
- Compared with the Java bdq_workbench on a seven-record dataset, 902 of 910
  Responses are equal; the eight others are a documented Java workbench
  behaviour (later Amendments evaluate the original values, not the amended
  working copy). See `scripts/differential/README.md`.
- The spatial Tests need the datasets fetched once with `bdq-qc-data fetch`.
