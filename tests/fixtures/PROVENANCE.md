# Provenance of the test fixtures

## Recorded authority fixtures

Workbench-owned, byte-identical copies of the recorded provider answers that
`py_bdq_qc` (https://github.com/FilteredPush/py_bdq_qc) replays in its own tests, copied
from `tests/fixtures/` at library commits `caf00e041e7afea9f92f8e21ea6e55fce01ac91bc58ba06b50619c217ef70c34`
(the first six) and `86ac192d920b841741fb8ef131eaa1699930f220236311eabb445d6a98fce3f9`
(the three annotation fixtures, added by the library's Step 17). `name_worms.json` is from Step 16a, de1016c; `name_catalogue_of_life.json` was refreshed from library commit `d168c6839bd3d081f0c892c7b1ee9e26ad6e4fe92c50af116498f42781286a96` (2026-12-30, three more recorded fuzzy-search requests for `VALIDATION_SCIENTIFICNAME_FOUND`); `name_irmng.json` is unchanged since Step 13a, 66d5e37; `getty_tgn.json` was added at library commit
`4910d9f22234478757a7f219a50cb434e4ad1d69090ed1aac1f660d2181919e7`, Step 15, recorded from the Getty TGN
web service `TGNGetTermMatch`, 2026-12-28. The library records name authorities with
`tools/record_name_authorities.py` (development only, needs the network); the Catalogue of Life
files come from ChecklistBank dataset 3LR (the then-latest release), the rank vocabulary from
rs.gbif.org, the vocabularies from the GBIF vocabulary API, WoRMS and IRMNG from their Aphia
REST services. Annotation responses come from AnnoSys, the GBIF occurrence API and a generic
Web Annotation endpoint. Replay is strict: an unrecorded request fails, with no network fallback.
The Catalogue of Life changes with each release, so refreshing a file can change expected rows.

To refresh: copy the nine files from a newer library checkout, update the commit and the
SHA-256 values below, and rerun `python tests/conformance.py tests/fixtures/tg2_validation_wide.csv`.
`tests/test_conformance.py` checks the hashes.

| File | Provider name | SHA-256 |
|---|---|---|
| gbif_vocabularies.json | gbif-vocabularies | 0b1f25f91b8bfc98abf6663631c2853078db40863961517d7e9dc9deca1e9bfa |
| gbif_rank_vocabulary.json | gbif-rank-vocabulary | bba55c94a050bc332335529423c6e1cb647a34f77739302b59462afc582d35a8 |
| name_catalogue_of_life.json | catalogue-of-life | 84df187d24b29b188161c79700456976a0814c7234192de5ac522ed16ac9de27 |
| name_worms.json | worms | 8351320be4942d2640372e1addf85b2b7847ca1ab1e2688e6d45e396e4c026bb |
| name_irmng.json | irmng | 0b6ce343cf216c3d91af73475c86194cd170c08911e346d8e95e91e12d3a955f |
| getty_tgn.json | getty-tgn | 5225e86b7d7140e2880549783bde142de9f1d836c5f7d0c7c74f16bf5e50ca7b |
| annosys.json | annosys | d9cccadbd94f3816ae44a0c16a704590390077ea16918d67902b09c51ccf55cd |
| gbif_occurrences.json | gbif-occurrences | af2ce506d742c80c8c9a97bf6917d55e6cc1ca66bc9144678869c5efa2e06815 |
| web_annotation.json | web-annotation | c5472b6b5cb284f1256bb185d012faa4d09c4a2ae834f829bd92d99c0d54754e |

## TG2 validation data

- `tg2_validation_extract.csv`: the 237 TIME and vocabulary rows pinned in W3 to W9.
- `tg2_validation_wide.csv`: a copy of `bdq/tg2/_review/docs/guide/implementers/TG2_test_validation_data.csv`
  (tdwg/bdq, 1,151 rows, 110 Tests), the reference the library is also checked against; used by the
  conformance test so that every NAME and SPACE row of the Tests the library registers is compared.

| File | SHA-256 |
|---|---|
| tg2_validation_extract.csv | 0804070074408313d8267b2467d09e3ed8c283d53ef19c07f66879667a01cd14 |
| tg2_validation_wide.csv | 78d2ab41ff8a89f8a94a4e01c807d708459810145b8ae10be893d0aeb2cf3711 |
