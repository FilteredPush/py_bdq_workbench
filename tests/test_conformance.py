"""W9b: workbench against ``bdq-run`` on the NAME and SPACE Tests, five replayed providers.

Counts derive from the library's registry, so a library that registers more Tests widens
the check without editing it.
"""

import hashlib
import re

from bdq_qc.ffdq import discover

from conformance import (
    ALL_REPLAYED,
    AUTHORITY_FILES,
    FIXTURES,
    NAME_TERMS,
    SPACE_TERMS,
    WIDE_EXTRACT,
    compare,
    domain_labels,
    implemented_labels,
    read_rows,
)


def test_fixture_copies_match_their_recorded_hashes():
    recorded = dict(
        re.findall(
            r"\| (\S+\.(?:json|csv)) .*?\| ([0-9a-f]{64}) \|",
            (FIXTURES / "PROVENANCE.md").read_text(),
        )
    )
    files = [*AUTHORITY_FILES.values(), FIXTURES / "tg2_validation_extract.csv", WIDE_EXTRACT]
    for path in files:
        assert hashlib.sha256(path.read_bytes()).hexdigest() == recorded[path.name], path.name


def test_the_five_fixtures_serve_every_registered_provider_of_a_singlerecord_test():
    registry = discover()
    needed = {
        provider
        for label in registry.labels()
        if registry.info(label).resource_type == "SingleRecord"
        for provider in registry.info(label).providers
    }
    assert needed <= ALL_REPLAYED


def test_wide_extract_has_rows_for_every_name_and_space_test_registered():
    rows = read_rows(WIDE_EXTRACT)
    present = {row["Label"] for row in rows}
    for terms in (NAME_TERMS, SPACE_TERMS):
        labels = domain_labels(terms)
        assert labels
        assert set(labels) <= present, sorted(set(labels) - present)
        assert set(labels) <= set(implemented_labels(ALL_REPLAYED))


def test_workbench_equals_bdq_run_on_the_wide_extract(tmp_path):
    rows = read_rows(WIDE_EXTRACT)
    labels = set(implemented_labels(ALL_REPLAYED))
    expected = sum(1 for row in rows if row["Label"] in labels)
    total, differences = compare(WIDE_EXTRACT, tmp_path)
    assert total == expected
    assert differences == []
