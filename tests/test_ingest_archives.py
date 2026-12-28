import json
import warnings
import zipfile

import pytest

from archives import (
    OCCURRENCE_META,
    data_package,
    event_archive,
    occurrence_archive,
    write,
    zipped,
)
from bdq_workbench.ingest import (
    JoinPolicy,
    JoinPolicyError,
    RowType,
    View,
    build_dataset,
    detect_format,
    open_input,
    read_dwca,
    read_schema,
    relation_stats,
    suggest_view,
    view_from_yaml,
    view_to_yaml,
)
from bdq_workbench.ingest.relational import Join, TermMapping
from bdq_workbench.model import describe_record
from bdq_workbench.terms import TermResolver

R = TermResolver()


@pytest.fixture(params=["directory", "zip", "zip-in-folder"])
def occurrence(request, tmp_path):
    root = occurrence_archive(tmp_path / "src")
    if request.param == "directory":
        return root
    return zipped(root, tmp_path / "occ.zip", "dwca" if request.param == "zip-in-folder" else "")


def values(dataset, *terms):
    return [tuple(r.get(t) for t in terms) for r in dataset.records()]


def test_meta_xml_core_and_extension(occurrence):
    schema = read_dwca(occurrence)
    core, media = schema.tables
    assert (core.name, core.row_type, core.declared_core) == (
        "occurrence.txt",
        RowType.OCCURRENCE,
        True,
    )
    assert core.term_columns == (
        "dwc:scientificName",
        "dwc:eventDate",
        "dwc:country",
        "dwc:kingdom",  # a default with no column is a constant in every row
    )
    assert core.id_column == "id"
    assert media.term_columns == ("dcterms:identifier", "dcterms:title")
    assert [r.describe() for r in schema.relationships] == [
        "multimedia.txt(coreid) -> occurrence.txt(id)"
    ]
    rows = list(core.items())
    assert rows[0][0].file == "occurrence.txt" and rows[0][0].line == 2
    assert rows[0][1]["dwc:scientificName"] == "Puma concolor"
    assert rows[0][1]["dwc:kingdom"] == "Animalia"
    assert rows[1][1]["dwc:eventDate"] == ""  # an empty cell is an empty string
    assert "dwc:country" not in rows[2][1]  # a short row leaves the cell absent
    assert detect_format(occurrence) == "dwca"


def test_open_reads_core_alone_by_default(occurrence):
    opened = open_input(occurrence, R)
    assert opened.dataset.terms == (
        "dwc:scientificName",
        "dwc:eventDate",
        "dwc:country",
        "dwc:kingdom",
    )
    assert values(opened.dataset, "dwc:scientificName", "dwc:country")[2] == ("Quercus alba", None)
    assert not opened.dataset.relational
    assert any("multimedia.txt" in n and "not joined" in n for n in opened.notes)


@pytest.mark.parametrize(
    "policy, expected",
    [
        (JoinPolicy.FIRST, ["http://example.org/a.jpg", "http://example.org/c.jpg", None]),
        (JoinPolicy.LAST, ["http://example.org/b.jpg", "http://example.org/c.jpg", None]),
        (
            JoinPolicy.AGGREGATE,
            [
                "http://example.org/a.jpg | http://example.org/b.jpg",
                "http://example.org/c.jpg",
                None,
            ],
        ),
        (JoinPolicy.REJECT, ["", "http://example.org/c.jpg", None]),
    ],
)
def test_flattening_policies(occurrence, policy, expected):
    opened = open_input(occurrence, R, auto_view=True, policies={"multimedia.txt": policy})
    assert opened.dataset.relational
    assert [r.get("dcterms:identifier") for r in opened.dataset.records()] == expected
    first = next(iter(opened.dataset.records()))
    assert first.get("dwc:scientificName") == "Puma concolor"
    if policy is not JoinPolicy.REJECT:  # a rejected value has no single source cell
        assert first.origins["dcterms:identifier"][0].source.file == "multimedia.txt"
    assert any("have no related row" in n for n in opened.notes)


def test_error_policy_stops_with_the_rows_named(occurrence):
    schema = read_schema(occurrence, R)
    view = suggest_view(schema)
    assert view.policy_for("multimedia.txt") is JoinPolicy.ERROR  # chosen explicitly later
    with pytest.raises(JoinPolicyError, match=r"multimedia.txt.*occurrence.txt line 2"):
        build_dataset(schema, view)


def test_expand_makes_one_record_per_related_row(occurrence):
    opened = open_input(
        occurrence, R, auto_view=True, policies={"multimedia.txt": JoinPolicy.EXPAND}
    )
    records = list(opened.dataset.records())
    assert [r.number for r in records] == [1, 2, 3, 4]
    assert [r.get("dcterms:identifier") for r in records] == [
        "http://example.org/a.jpg",
        "http://example.org/b.jpg",
        "http://example.org/c.jpg",
        None,
    ]
    assert records[1].get("dwc:scientificName") == "Puma concolor"
    assert (records[1].related.file, records[1].related.line) == ("multimedia.txt", 3)
    assert records[3].related is None
    assert "multimedia.txt, line 3" in describe_record(records[1])


def test_suggestion_uses_first_where_it_cannot_matter(tmp_path):
    schema = read_schema(event_archive(tmp_path / "e"), R)
    stats = relation_stats(schema, "occurrence.csv")
    assert (stats["event.csv"].without, stats["event.csv"].with_many) == (1, 0)
    view = suggest_view(schema)
    assert view.grain == "occurrence.csv"
    assert view.policy_for("event.csv") is JoinPolicy.FIRST
    assert [m.term for m in view.mappings] == [
        "dwc:occurrenceID",
        "dwc:scientificName",
        "dwc:eventID",
        "dwc:eventDate",
        "dwc:country",
    ]


def test_event_core_with_occurrence_extension_grain(tmp_path):
    root = event_archive(tmp_path / "e")
    schema = read_schema(root, R)
    assert [t.row_type for t in schema.tables] == [RowType.EVENT, RowType.OCCURRENCE]
    assert schema.default_grain().name == "occurrence.csv"
    opened = open_input(root, R, auto_view=True)
    rows = values(opened.dataset, "dwc:occurrenceID", "dwc:eventDate", "dwc:country")
    assert rows == [
        ("o1", "2021-05-06", "US"),
        ("o2", "2021-05-06", "US"),
        ("o3", "2021-07-08", "CA"),
        ("o4", None, None),  # its event is not in the archive
    ]
    assert [r.get("dwc:scientificName") for r in opened.dataset.records()][2] == "Quercus\nalba"
    lines = [r.source.line for r in opened.dataset.records()]
    assert lines == [2, 3, 4, 6]  # a quoted line break moves the next row's line
    assert any(
        "1 of 4 occurrence.csv rows have no related row in event.csv" in n for n in opened.notes
    )
    by_event = open_input(root, R, table="event")
    assert by_event.dataset.name.endswith(":event.csv")
    assert len(list(by_event.dataset.records())) == 2


def test_view_yaml_round_trip_and_fingerprint(tmp_path):
    root = event_archive(tmp_path / "e")
    schema = read_schema(root, R)
    view = suggest_view(schema)
    text = view_to_yaml(view)
    assert "policy: first" in text and "dwc:eventDate" in text
    assert view_from_yaml(text, R) == view
    path = write(tmp_path / "view.yaml", text)
    assert open_input(root, R, view=path).view == view

    # a changed archive no longer fits the saved view
    meta = (root / "meta.xml").read_text()
    write(
        root / "meta.xml",
        meta.replace('<field index="2" term="http://rs.tdwg.org/dwc/terms/country"/>', ""),
    )
    with pytest.raises(ValueError, match="other tables, columns"):
        open_input(root, R, view=path)
    stripped = write(
        tmp_path / "view2.yaml", text.replace(f"fingerprint: {view.fingerprint}\n", "")
    )
    with pytest.raises(ValueError, match="no column dwc:country"):
        open_input(root, R, view=stripped)


def test_view_is_checked_against_the_schema(tmp_path):
    schema = read_schema(event_archive(tmp_path / "e"), R)
    bad = View(
        "occurrence.csv",
        (Join("event.csv", JoinPolicy.FIRST), Join("nope.csv", JoinPolicy.FIRST)),
        (TermMapping("dwc:x", "event.csv", "dwc:missing"), TermMapping("dwc:y", "zzz", "dwc:y")),
    )
    with pytest.raises(ValueError) as error:
        build_dataset(schema, bad)
    message = str(error.value)
    for part in ("nope.csv is not in the dataset", "no column dwc:missing", "table zzz"):
        assert part in message
    with pytest.raises(ValueError, match="only one joined table can be expanded"):
        build_dataset(
            schema,
            View(
                "event.csv",
                (
                    Join("occurrence.csv", JoinPolicy.EXPAND),
                    Join("occurrence.csv", JoinPolicy.EXPAND),
                ),
                (TermMapping("dwc:eventID", "event.csv", "dwc:eventID"),),
            ),
        )
    for text in ("[]", "bdq_dataset_view: 2", "bdq_dataset_view: 1\ngrain: x\njoins: [{table: a}]"):
        with pytest.raises(ValueError):
            view_from_yaml(text)


def test_no_meta_xml_reads_the_one_data_file(tmp_path):
    root = tmp_path / "plain"
    write(root / "occurrence.txt", "occurrenceID\tcountry\no1\tUS\n")
    opened = open_input(root, R)
    assert values(opened.dataset, "dwc:occurrenceID", "dwc:country") == [("o1", "US")]
    assert any("no meta.xml" in n for n in opened.notes)
    with pytest.raises(ValueError, match="no meta.xml and no .txt"):
        read_schema(write(tmp_path / "empty" / "readme.md", "x").parent, R)


def test_encoding_nul_and_separators(tmp_path):
    root = tmp_path / "enc"
    meta = OCCURRENCE_META.replace(
        'encoding="UTF-8" fieldsTerminatedBy="\\t" linesTerminatedBy="\\n"',
        'encoding="ISO-8859-1" fieldsTerminatedBy="\\t"',
        1,
    )
    write(root / "meta.xml", meta)
    write(
        root / "occurrence.txt",
        "id\tscientificName\teventDate\tcountry\no1\tMu\xf1oz\tx\x00y\tUS\n".encode("latin-1"),
    )
    write(root / "multimedia.txt", "coreid\tidentifier\ttitle\n")
    (record,) = open_input(root, R).dataset.records()
    assert (record.get("dwc:scientificName"), record.get("dwc:eventDate")) == ("Muñoz", "x\x00y")


@pytest.mark.parametrize(
    "edit, message",
    [
        (lambda m: "<!DOCTYPE archive [<!ENTITY a 'b'>]>" + m, "DOCTYPE"),
        (
            lambda m: m.replace("archive>", "other>").replace("<archive", "<other"),
            "does not describe an archive",
        ),
        (lambda m: m[: len(m) // 2], "not well-formed"),
        (lambda m: m.replace("occurrence.txt", "missing.txt"), "missing.txt is not in"),
        (lambda m: m.replace("occurrence.txt", "../outside.txt"), "leaves the dataset"),
        (lambda m: m.replace("occurrence.txt", "http://example.org/o.txt"), "only relative paths"),
        (
            lambda m: m.replace(
                'fieldsTerminatedBy="\\t" linesTerminatedBy="\\n"', 'fieldsTerminatedBy="||"'
            ),
            "one character",
        ),
        (
            lambda m: m.replace(
                'encoding="UTF-8" fieldsTerminated', 'encoding="NOPE" fieldsTerminated'
            ),
            "unknown text encoding",
        ),
        (
            lambda m: m.replace(
                'index="2" term="http://rs.tdwg.org/dwc/terms/eventDate"',
                'index="1" term="http://rs.tdwg.org/dwc/terms/eventDate"',
            ),
            "named twice",
        ),
    ],
)
def test_malformed_archives_are_refused_clearly(tmp_path, edit, message):
    root = occurrence_archive(tmp_path / "bad")
    write(root / "meta.xml", edit(OCCURRENCE_META))
    with pytest.raises((ValueError, FileNotFoundError), match=message):
        list(open_input(root, R).dataset.records())


def test_zip_streams_are_closed(tmp_path):
    archive = zipped(occurrence_archive(tmp_path / "a"), tmp_path / "a.zip")
    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        assert len(list(open_input(archive, R).dataset.records())) == 3
    assert zipfile.is_zipfile(archive)


@pytest.fixture(params=["directory", "zip", "manifest"])
def package(request, tmp_path):
    root = data_package(tmp_path / "dp")
    if request.param == "directory":
        return root
    if request.param == "zip":
        return zipped(root, tmp_path / "dp.zip", "pkg")
    return root / "datapackage.json"


def test_data_package_resources_dialects_and_keys(package):
    assert detect_format(package) == "datapackage"
    schema = read_schema(package, R)
    assert [t.name for t in schema.tables] == ["occurrence", "event", "media"]
    assert [t.row_type for t in schema.tables] == [RowType.OCCURRENCE, RowType.EVENT, RowType.OTHER]
    event = schema.table("event")
    assert event.term_columns == ("dwc:eventID", "dwc:eventDate", "dwc:country")  # header row names
    assert any("schema of event https://example.org" in n and "remote" in n for n in schema.notes)
    assert {r.describe() for r in schema.relationships} == {
        "occurrence(dwc:eventID) -> event(dwc:eventID)",
        "media(dwc:occurrenceID) -> occurrence(dwc:occurrenceID)",
    }
    assert [(s.file, s.line) for s, _ in schema.table("media").items()] == [
        ("data/media-1.csv", 1),
        ("data/media-1.csv", 2),
        ("data/media-2.csv", 1),
    ]
    rows = [v for _, v in event.items()]
    assert rows[0]["dwc:country"] is None  # the dialect's null sequence reads as absent
    assert rows[1]["dwc:country"] == "CA"


def test_data_package_view(package):
    opened = open_input(package, R, auto_view=True, policies={"media": JoinPolicy.AGGREGATE})
    assert values(
        opened.dataset, "dwc:occurrenceID", "dwc:eventDate", "dwc:country", "dwc:identifier"
    ) == [
        ("o1", "2021-05-06", None, "http://example.org/1.jpg | http://example.org/2.jpg"),
        ("o2", "2021-05-06", None, None),
        ("o3", "2021-07-08", "CA", "http://example.org/3.jpg"),
    ]
    first = next(iter(opened.dataset.records()))
    assert first.origins["dwc:eventDate"][0].table == "event"
    assert first.origins["dwc:eventDate"][0].source.line == 2


def test_data_package_inferred_link_when_no_foreign_key(tmp_path):
    root = data_package(tmp_path / "dp")
    descriptor = json.loads((root / "datapackage.json").read_text())
    del descriptor["resources"][0]["schema"]["foreignKeys"]
    write(root / "datapackage.json", json.dumps(descriptor))
    schema = read_schema(root, R)
    inferred = [r for r in schema.relationships if not r.declared]
    assert [r.describe() for r in inferred] == [
        "occurrence(dwc:eventID) -> event(dwc:eventID) (inferred)"
    ]


@pytest.mark.parametrize(
    "edit, message",
    [
        (lambda d: d["resources"][0].update(path="../x.csv"), "leaves the dataset"),
        (lambda d: d["resources"][0].update(path="data/none.csv"), "none.csv is not in"),
        (lambda d: d.update(resources=[]), "lists no resources"),
        (lambda d: d["resources"][1].update(dialect={"delimiter": ";;"}), "one character"),
        (lambda d: d["resources"][0].update(encoding="nope"), "unknown text encoding"),
    ],
)
def test_data_package_errors(tmp_path, edit, message):
    root = data_package(tmp_path / "dp")
    descriptor = json.loads((root / "datapackage.json").read_text())
    edit(descriptor)
    write(root / "datapackage.json", json.dumps(descriptor))
    with pytest.raises((ValueError, FileNotFoundError), match=message):
        list(open_input(root, R).dataset.records())


def test_remote_and_inline_resources_are_skipped_with_a_note(tmp_path):
    root = data_package(tmp_path / "dp")
    descriptor = json.loads((root / "datapackage.json").read_text())
    descriptor["resources"] += [
        {"name": "remote", "path": "https://example.org/x.csv"},
        {"name": "inline", "data": [["a"], ["b"]]},
    ]
    write(root / "datapackage.json", json.dumps(descriptor))
    schema = read_schema(root, R)
    assert [t.name for t in schema.tables] == ["occurrence", "event", "media"]
    assert any("remote" in n for n in schema.notes) and any(
        "inline data" in n for n in schema.notes
    )


def test_options_for_the_wrong_input(tmp_path):
    csv_file = write(tmp_path / "d.csv", "occurrenceID\no1\n")
    with pytest.raises(ValueError, match="archives and packages only"):
        open_input(csv_file, R, auto_view=True)
    assert detect_format(csv_file) == "delimited"
    archive = occurrence_archive(tmp_path / "a")
    with pytest.raises(ValueError, match="no table 'nope'"):
        open_input(archive, R, table="nope")
    with pytest.raises(ValueError, match="use --auto-view"):
        open_input(archive, R, policies={"multimedia.txt": JoinPolicy.FIRST})
    with pytest.raises(ValueError, match="not related"):
        open_input(archive, R, auto_view=True, policies={"zzz": JoinPolicy.FIRST})
