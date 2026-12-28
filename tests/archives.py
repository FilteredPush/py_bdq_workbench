"""Small synthetic Darwin Core Archives and Data Packages, written into a directory.

Every value is made up. ``zipped`` turns a directory into a zip file, optionally
with the content in one top-level folder, as some tools write it.
"""

import json
import zipfile
from pathlib import Path

DWC = "http://rs.tdwg.org/dwc/terms/"
OCCURRENCE_META = f"""<?xml version="1.0" encoding="UTF-8"?>
<archive xmlns="http://rs.tdwg.org/dwc/text/" metadata="eml.xml">
  <core encoding="UTF-8" fieldsTerminatedBy="\\t" linesTerminatedBy="\\n" fieldsEnclosedBy=""
        ignoreHeaderLines="1" rowType="{DWC}Occurrence">
    <files><location>occurrence.txt</location></files>
    <id index="0"/>
    <field index="1" term="{DWC}scientificName"/>
    <field index="2" term="{DWC}eventDate"/>
    <field index="3" term="{DWC}country"/>
    <field term="{DWC}kingdom" default="Animalia"/>
  </core>
  <extension encoding="UTF-8" fieldsTerminatedBy="\\t" fieldsEnclosedBy="" ignoreHeaderLines="1"
             rowType="http://rs.gbif.org/terms/1.0/Multimedia">
    <files><location>multimedia.txt</location></files>
    <coreid index="0"/>
    <field index="1" term="http://purl.org/dc/terms/identifier"/>
    <field index="2" term="http://purl.org/dc/terms/title"/>
  </extension>
</archive>
"""
OCCURRENCES = (
    "id\tscientificName\teventDate\tcountry\n"
    "occ1\tPuma concolor\t2020-01-02\tUS\n"
    "occ2\tAcer rubrum\t\tCA\n"
    "occ3\tQuercus alba\t2020-03-04\n"
)
MULTIMEDIA = (
    "coreid\tidentifier\ttitle\n"
    "occ1\thttp://example.org/a.jpg\tside\n"
    "occ1\thttp://example.org/b.jpg\ttop\n"
    "occ2\thttp://example.org/c.jpg\t\n"
)

EVENT_META = f"""<archive xmlns="http://rs.tdwg.org/dwc/text/">
  <core fieldsTerminatedBy="," fieldsEnclosedBy='"' ignoreHeaderLines="1"
        rowType="{DWC}Event">
    <files><location>event.csv</location></files>
    <id index="0"/>
    <field index="0" term="{DWC}eventID"/>
    <field index="1" term="{DWC}eventDate"/>
    <field index="2" term="{DWC}country"/>
  </core>
  <extension fieldsTerminatedBy="," fieldsEnclosedBy='"' ignoreHeaderLines="1"
             rowType="{DWC}Occurrence">
    <files><location>occurrence.csv</location></files>
    <coreid index="0"/>
    <field index="1" term="{DWC}occurrenceID"/>
    <field index="2" term="{DWC}scientificName"/>
  </extension>
</archive>
"""
EVENTS = "eventID,eventDate,country\ne1,2021-05-06,US\ne2,2021-07-08,CA\n"
EVENT_OCCURRENCES = (
    "eventID,occurrenceID,scientificName\n"
    "e1,o1,Puma concolor\n"
    "e1,o2,Acer rubrum\n"
    'e2,o3,"Quercus\nalba"\n'
    "e9,o4,Orphan sp.\n"
)


def write(path: Path, text: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, str):
        text = text.encode("utf-8")
    path.write_bytes(text)
    return path


def occurrence_archive(root: Path) -> Path:
    write(root / "meta.xml", OCCURRENCE_META)
    write(root / "occurrence.txt", OCCURRENCES)
    write(root / "multimedia.txt", MULTIMEDIA)
    return root


def event_archive(root: Path) -> Path:
    write(root / "meta.xml", EVENT_META)
    write(root / "event.csv", EVENTS)
    write(root / "occurrence.csv", EVENT_OCCURRENCES)
    return root


def zipped(root: Path, target: Path, folder: str = "") -> Path:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(root.rglob("*")):
            if file.is_file():
                name = file.relative_to(root).as_posix()
                archive.write(file, f"{folder}/{name}" if folder else name)
    return target


def data_package(root: Path) -> Path:
    descriptor = {
        "name": "synthetic",
        "resources": [
            {
                "name": "occurrence",
                "path": "data/occurrence.csv",
                "schema": {
                    "fields": [
                        {"name": "occurrenceID"},
                        {"name": "eventID"},
                        {"name": "scientificName"},
                    ],
                    "primaryKey": "occurrenceID",
                    "foreignKeys": [
                        {
                            "fields": "eventID",
                            "reference": {"resource": "event", "fields": "eventID"},
                        }
                    ],
                },
            },
            {
                "name": "event",
                "path": "data/event.tsv",
                "schema": "https://example.org/schemas/event.json",
                "dialect": {"delimiter": "\t", "nullSequence": "NA"},
            },
            {
                "name": "media",
                "path": ["data/media-1.csv", "data/media-2.csv"],
                "dialect": "dialects/semicolon.json",
                "schema": {
                    "fields": [{"name": "occurrenceID"}, {"name": "identifier"}],
                    "foreignKeys": [
                        {
                            "fields": ["occurrenceID"],
                            "reference": {"resource": "occurrence", "fields": ["occurrenceID"]},
                        }
                    ],
                },
            },
        ],
    }
    write(root / "datapackage.json", json.dumps(descriptor))
    write(
        root / "data/occurrence.csv",
        "occurrenceID,eventID,scientificName\n"
        "o1,e1,Puma concolor\no2,e1,Acer rubrum\no3,e2,Poa annua\n",
    )
    write(
        root / "data/event.tsv",
        "eventID\teventDate\tcountry\ne1\t2021-05-06\tNA\ne2\t2021-07-08\tCA\n",
    )
    write(root / "dialects/semicolon.json", json.dumps({"delimiter": ";", "header": False}))
    write(root / "data/media-1.csv", "o1;http://example.org/1.jpg\no1;http://example.org/2.jpg\n")
    write(root / "data/media-2.csv", "o3;http://example.org/3.jpg\n")
    return root
