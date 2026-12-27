"""Loading the sample bank data as if it happened just now."""

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Any, Literal

from capsule.database import Connection
from capsule.ingest.pipeline import Ingester
from capsule.ingest.records import Message, Source

BATCH = 1000


class NotLoaded(RuntimeError):
    pass


def load_phase(
    connection: Connection,
    ingester: Ingester,
    sources: Sequence[Source],
    folder: Path,
    phase: Literal["before", "after"],
) -> int:
    """Store the first data, or the late and corrected data. Returns how many facts were added."""
    sample = json.loads((folder / "answers.json").read_text("utf-8"))
    shift = _shift(connection, sample, folder, new=phase == "before")
    added = 0
    for source in sources:
        path = folder / phase / f"{source.name}.jsonl"
        if path.exists():
            for messages in batched(_messages(path, source, shift, phase), BATCH):
                added += ingester.ingest(source, messages).added
    return added


def _shift(
    connection: Connection, sample: Mapping[str, Any], folder: Path, *, new: bool
) -> timedelta:
    """How far to move the sample. Once loaded, it stays where the first load put it."""
    alerted = sample["alerts"][0]["transactionId"]
    row = connection.execute(
        "SELECT happened_at FROM facts WHERE kind = 'transactions' AND source_key = %s"
        " ORDER BY revision LIMIT 1",
        [alerted],
    ).fetchone()
    if row is not None:
        with (folder / "before" / "transactions.jsonl").open(encoding="utf-8") as lines:
            original = next(line for line in lines if f'"{alerted}"' in line)
        moved: timedelta = row[0] - datetime.fromisoformat(json.loads(original)["occurred_at"])
        return moved
    if not new:
        raise NotLoaded("load the first data before the late data")
    # A few seconds back, so a clock slightly behind this one still sees the past.
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=5)
    return now - datetime.fromisoformat(sample["asOf"])


def _messages(path: Path, source: Source, shift: timedelta, phase: str) -> Iterator[Message]:
    with path.open("rb") as lines:
        for number, line in enumerate(lines):
            moved = _moved(line.rstrip(b"\r\n"), source.event_time, shift)
            yield Message(moved, f"demo/{phase}/{path.name}#{number}")


def _moved(line: bytes, field: str, shift: timedelta) -> bytes:
    """The record with its event time moved. Records that are broken on purpose stay broken."""
    try:
        record = json.loads(line)
        moment = datetime.fromisoformat(record[field])
        if moment.tzinfo is None:
            return line
    except (ValueError, KeyError, TypeError):
        return line
    record[field] = (moment + shift).isoformat()
    return json.dumps(record, ensure_ascii=False).encode()
