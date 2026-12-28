"""Names of records for reports: values from the data, never internal numbers alone."""

from .record import Record


def _present(record: Record, *terms: str) -> list[str]:
    return [v for term in terms if (v := record.get(term)) and v.strip()]


def describe_record(record: Record) -> str:
    """``institutionCode:collectionCode:catalogNumber`` where available.

    Without a catalog number the codes are followed by the record's identifier
    (``occurrenceID …``); records with neither fall back to their dataset and
    identifier terms and finally to their position in the input.
    """
    codes = _present(record, "dwc:institutionCode", "dwc:collectionCode")
    catalog = _present(record, "dwc:catalogNumber")
    if catalog:
        label = ":".join(codes + catalog)
    else:
        dataset = _present(record, "dwc:datasetName", "dwc:datasetID")
        identifier = [
            f"{term.split(':')[1]} {value}"
            for term in ("dwc:occurrenceID", "dwc:recordNumber", "dwc:eventID")
            if (value := record.get(term)) and value.strip()
        ]
        label = ":".join(codes + dataset[:1] + identifier[:1])
    if not label:
        label = f"record {record.number}"
    if record.source is not None:
        label += f" ({record.source.file}, line {record.source.line}"
        if record.related is not None:
            label += f"; {record.related.file}, line {record.related.line}"
        label += ")"
    return label
