"""The response stream as JSON Lines."""

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO

from .execute import RecordResponse


def _line(response: RecordResponse) -> str:
    source = response.source
    return json.dumps(
        {
            "record": response.record,
            "file": source.file if source else None,
            "line": source.line if source else None,
            "label": response.label,
            "guid": response.guid,
            "version": response.version,
            "kind": response.kind,
            "status": response.status,
            "result": response.result,
            "comment": response.comment,
        },
        ensure_ascii=False,
    )


def write_jsonl(responses: Iterable[RecordResponse], handle: IO[str]) -> int:
    count = 0
    for response in responses:
        handle.write(_line(response) + "\n")
        count += 1
    return count


def read_jsonl(path: Path) -> Iterator[dict[str, object]]:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)
