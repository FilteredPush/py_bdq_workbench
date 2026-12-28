"""The single-worker executor: every selected Test on every record, in order.

Output order depends only on record order and Test order.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from bdq_qc.ffdq import DQResponse, Registry

from ..model import Dataset, SourceRef
from .binding import Binding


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
    dataset: Dataset, bindings: Sequence[Binding], registry: Registry
) -> Iterator[RecordResponse]:
    """Run the bindings on each record, record by record, Tests in the given order."""
    for record in dataset.records():
        for binding in bindings:
            response = registry.run_test(binding.info.guid, record.values, binding.parameters)
            yield to_record_response(binding, record.number, record.source, response)
