from pathlib import Path

import pytest

from bdq_workbench.ingest import read_delimited, read_header
from bdq_workbench.model import RecordFilter, describe_record
from bdq_workbench.terms import TermResolver

R = TermResolver()
BDQ = Path(__file__).resolve().parents[2] / "bdq/tg2/_review/docs/guide/implementers"


def write(tmp_path, text, name="d.csv"):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def test_reads_strings_and_absent_cells(tmp_path):
    path = write(tmp_path, "eventDate,year,country\n2020-01-02,2020,Peru\n,,\nshort\n")
    data = read_delimited(path, TermResolver())
    assert data.terms == ("dwc:eventDate", "dwc:year", "dwc:country")
    rows = list(data.records())
    assert rows[0].get("dwc:year") == "2020"
    assert rows[1].get("dwc:eventDate") == ""  # empty string stays a string
    assert rows[2].get("dwc:year") is None  # absent cell
    assert rows[2].get("dwc:nothere") is None
    assert [r.number for r in rows] == [1, 2, 3]
    assert [r.source.line for r in rows] == [2, 3, 4]


def test_rereadable_and_multiline_values(tmp_path):
    path = write(tmp_path, 'a,b\n"x\ny",1\nz,2\n')
    data = read_delimited(path)
    assert [r.source.line for r in data.records()] == [2, 4]
    assert [r.get("a") for r in data.records()] == ["x\ny", "z"]
    assert len(list(data.records())) == 2


def test_nul_and_whitespace_values_are_preserved(tmp_path):
    path = write(tmp_path, 'a,b\n"\x00","\x0e\x0f"\n" ",null\n')
    rows = list(read_delimited(path).records())
    assert [r.get("a") for r in rows] == ["\x00", " "]
    assert [r.get("b") for r in rows] == ["\x0e\x0f", "null"]


def test_tsv_and_explicit_delimiter(tmp_path):
    assert read_delimited(write(tmp_path, "a\tb\n1\t2\n", "d.tsv")).terms == ("a", "b")
    path = write(tmp_path, "a;b\n1;2\n", "d.csv")
    assert list(read_delimited(path, delimiter=";").records())[0].get("b") == "2"
    assert read_header(path, ";") == ["a", "b"]


def test_errors(tmp_path):
    with pytest.raises(ValueError, match="more than one column"):
        read_delimited(write(tmp_path, "year,dwc:year\n1,2\n"), TermResolver())
    with pytest.raises(ValueError, match="empty"):
        read_delimited(write(tmp_path, ""))
    with pytest.raises(ValueError, match="U\\+E000"):
        list(read_delimited(write(tmp_path, "a\n\ue000\n")).records())


def test_filters(tmp_path):
    path = write(tmp_path, "country,year\nPeru,2020\nChile,2021\nPeru,\n,2020\n")
    data = read_delimited(path, TermResolver())
    filtered, summary = data.filtered((RecordFilter.parse("country=Peru", R),))
    assert (summary.total, summary.kept) == (4, 2)
    assert [r.number for r in filtered.records()] == [1, 3]
    both, summary = data.filtered(
        (RecordFilter.parse("country=Peru|Chile", R), RecordFilter.parse("year=2020", R))
    )
    assert summary.kept == 1
    empty, summary = data.filtered((RecordFilter("dwc:country", ("",)),))
    assert [r.number for r in empty.records()] == [4]
    _, summary = data.filtered((RecordFilter("dwc:nothere", ("x",)),))
    assert summary.kept == 0 and summary.unknown_terms == ("dwc:nothere",)
    with pytest.raises(ValueError):
        RecordFilter.parse("novalue")


def test_describe_record(tmp_path):
    path = write(
        tmp_path,
        "institutionCode,collectionCode,catalogNumber,occurrenceID\n"
        "MCZ,Orn,1234,urn:x\nMCZ,Orn,,urn:y\n,,,\n",
    )
    rows = list(read_delimited(path, TermResolver()).records())
    assert describe_record(rows[0]) == "MCZ:Orn:1234 (d.csv, line 2)"
    assert describe_record(rows[1]) == "MCZ:Orn:occurrenceID urn:y (d.csv, line 3)"
    assert describe_record(rows[2]) == "record 3 (d.csv, line 4)"


@pytest.mark.skipif(not BDQ.exists(), reason="tdwg/bdq checkout not available")
@pytest.mark.parametrize(
    "name", ["TG2_test_validation_data.csv", "TG2_test_validation_data_nonprintingchars.csv"]
)
def test_conformance_files_round_trip(name):
    import csv

    path = BDQ / name
    rows = list(read_delimited(path).records())
    assert len(rows) in (1151, 199)
    with open(path, newline="", encoding="utf-8-sig") as handle:
        text = handle.read()
    expected = text.count("\x00")
    assert sum(v.count("\x00") for r in rows for v in r.values.values() if v) == expected
    assert rows[0].get("Label")
    del csv
