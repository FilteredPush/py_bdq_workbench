# Java workbench differential

`small_dwc.csv` and `small_dwc.zip` are the same seven synthetic Darwin Core
records, created for this project; no external occurrence dataset or licence is
involved. They exercise valid, missing, malformed and out-of-range values.

Run the Java workbench on `small_dwc.zip` and retain its tab-separated
`bdq-report-responses.txt`. Run this workbench on the same archive and compare:

```sh
bdq-workbench run scripts/differential/small_dwc.zip --tests all -o python.jsonl
python scripts/differential/compare.py JAVA-bdq-report-responses.txt python.jsonl \
    --ledger differences.tsv
```

The comparator rejects duplicate Response keys. It compares normalized
`(status, result)` values keyed by record, Test label and phase. Amendment maps
are normalized as sorted `term=value` pairs. Comments, ordering and provenance
are not compared. Measures and MultiRecord results are excluded; their separate
W5b checks compare the workbench with `bdq-run`. Strict development recordings
must cover every request made by the selected Tests and records; the fixtures
for the TG2 validation rows are not an arbitrary-dataset offline mode.

## Reviewed result (2026-12-29)

The saved run compared **910 SingleRecord Responses on each side**: 910 common
keys, **900 equal**, no external-unavailable Responses and no keys missing on
either side. The remaining **10 Responses** are one accepted upstream Java
workbench discrepancy:

| Test | Records | Java | Python |
|---|---|---|---|
| `AMENDMENT_COORDINATES_TRANSPOSED` | o1, o4, o5, o6, o7 | `INTERNAL_PREREQUISITES_NOT_MET` | `NOT_AMENDED` |
| `AMENDMENT_COUNTRYCODE_STANDARDIZED` | o1, o4, o5, o6, o7 | `INTERNAL_PREREQUISITES_NOT_MET` | `NOT_AMENDED` |

For each of these records, `AMENDMENT_COUNTRYCODE_FROM_COORDINATES` first
returns `FILLED_IN` and the Java report's final-value map contains the new
`dwc:countryCode` (`US`, `XZ` or `AU`). Nevertheless, Java's two later Amendment
calls report that `dwc:countryCode` is empty: they evaluated the original value
rather than the amended working copy. Python applies the earlier Amendment and
correctly evaluates the later Tests with the new value, as required by the
implementation guide's Amendment-phase model. This is therefore not a Python
defect and must not be "fixed" by discarding the working copy. Records o2 and
o3, where no country code was filled in or another prerequisite was absent,
agree on `INTERNAL_PREREQUISITES_NOT_MET`.

Apart from these ten explained upstream Responses, the normalized Java and
Python workbench Responses match. A future Java run that changes this count or
introduces another difference requires a new review; it is not covered by this
ledger.
