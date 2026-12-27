import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from capsule.definitions import load
from capsule.ingest.records import Message, Source

ROOT = Path(__file__).parents[2]
SOURCES = load(ROOT / "contexts" / "fraud.yaml").ingest_sources()

CUSTOMERS = Source(
    name="customers",
    topic="bank.customers",
    key="profile_id",
    event_time="updated_at",
    columns=frozenset({"name", "phone", "segment"}),
    personal=frozenset({"name", "phone"}),
)


def customer(**changes: Any) -> dict[str, Any]:
    record = {
        "profile_id": "p1",
        "customer_id": "c1",
        "updated_at": "2026-12-01T10:00:00+05:30",
        "name": "Nimali Perera",
        "phone": "+94770000000",
        "segment": "retail",
    }
    return record | changes


def message(number: int, record: dict[str, Any] | bytes) -> Message:
    data = record if isinstance(record, bytes) else json.dumps(record).encode()
    return Message(data, f"test/{number}")


@dataclass
class MemoryArchive:
    batches: dict[str, bytes] = field(default_factory=dict)
    unreadable: dict[str, bytes] = field(default_factory=dict)

    def save_batch(self, data: bytes) -> str:
        name = hashlib.sha256(data).hexdigest()
        self.batches[name] = data
        return name

    def save_unreadable(self, data: bytes) -> str:
        name = hashlib.sha256(data).hexdigest()
        self.unreadable[name] = data
        return name
