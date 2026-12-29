import pytest

from bdq_workbench.terms import TermResolver

KNOWN = {"dwc:eventDate", "dc:type", "dcterms:license", "dwc:type", "dwc:year", "oa:hasTarget"}


@pytest.mark.parametrize(
    "name, expected",
    [
        ("dwc:eventDate", "dwc:eventDate"),
        ("eventDate", "dwc:eventDate"),
        ("http://rs.tdwg.org/dwc/terms/eventDate", "dwc:eventDate"),
        ("http://purl.org/dc/terms/license", "dcterms:license"),
        ("license", "dcterms:license"),
        ("type", "dwc:type"),  # dwc: is preferred when several terms share a local name
        ("dc:type", "dc:type"),
        ("http://purl.org/dc/elements/1.1/type", "dc:type"),
        ("  year ", "dwc:year"),
        ("unknownTerm", "dwc:unknownTerm"),
        ("dwciri:recordedBy", "dwciri:recordedBy"),
        ("oa:hasTarget", "oa:hasTarget"),
        ("http://www.w3.org/ns/oa#hasTarget", "oa:hasTarget"),
    ],
)
def test_resolve(name, expected):
    assert TermResolver(KNOWN).resolve(name) == expected
