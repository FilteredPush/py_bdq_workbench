"""The single-worker executor: every selected Test on every record, in order.

Output order depends only on record order and Test order.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from bdq_qc.ffdq import DQResponse, Registry

from ..model import Dataset, SourceRef
from .binding import Binding, Unable

UNABLE_TO_RUN = "UNABLE_TO_RUN"


@dataclass(frozen=True)
class RecordResponse:
    """One Response for one record and one Test, with provenance."""

    record: int
    source: SourceRef | None
    label: str
    guid: str
    version: str
    kind: str
    status: str
    result: Any
    comment: str


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    return value


def to_record_response(
    binding: Binding, number: int, source: SourceRef | None, response: Any
) -> RecordResponse:
    assert isinstance(response, DQResponse)
    info = binding.info
    return RecordResponse(
        number,
        source,
        info.label,
        info.guid,
        info.version,
        info.kind,
        _plain(response.status),
        _plain(response.result),
        response.comment,
    )


def execute(
    dataset: Dataset, items: Sequence[Binding | Unable], registry: Registry
) -> Iterator[RecordResponse]:
    """Run the items on each record, record by record, in the given order."""
    for record in dataset.records():
        for item in items:
            if isinstance(item, Unable):
                yield RecordResponse(
                    record.number,
                    record.source,
                    item.label,
                    item.guid,
                    item.version,
                    item.kind,
                    UNABLE_TO_RUN,
                    None,
                    item.reason,
                )
                continue
            response = registry.run_test(item.info.guid, record.values, item.parameters)
            yield to_record_response(item, record.number, record.source, response)
