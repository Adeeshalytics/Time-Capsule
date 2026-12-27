"""The running mock bank, through Kafka and files, into the fact history."""

import json
import os
import time
import urllib.request
from typing import Any
from uuid import uuid4

import pytest

from capsule.database import Connection
from capsule.history import verify_facts
from capsule.ingest.bank import SOURCES
from capsule.ingest.pipeline import Ingester
from capsule.ingest.readers import FileReader, KafkaReader, kafka_consumer
from capsule.privacy import Vault
from capsule.settings import kafka_servers, object_client
from capsule.signing import Signer
from tests.ingest.helpers import MemoryArchive

pytestmark = [
    pytest.mark.database,
    pytest.mark.objects,
    pytest.mark.kafka,
    pytest.mark.bank,
]

# A fixed moment makes the bank send identical data on every run.
AS_OF = "2026-12-01T10:10:00Z"


def bank(method: str, path: str) -> Any:
    root = os.environ.get("CAPSULE_BANK_URL", "http://127.0.0.1:8085")
    request = urllib.request.Request(f"{root}/{path}?asOf={AS_OF}", method=method)
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def test_the_same_facts_arrive_by_kafka_and_by_file(connection: Connection, signer: Signer) -> None:
    vault = Vault(Vault.new_master_key())
    ingester = Ingester(connection, MemoryArchive(), vault, signer, uuid4())

    def one(query: str) -> Any:
        row = connection.execute(query.encode()).fetchone()
        assert row is not None
        return row[0]

    for phase in ("before", "after"):
        assert bank("POST", f"events/{phase}")["events"] > 0
        assert bank("POST", f"files/{phase}")["files"] > 0
    changes = len(bank("GET", "answers")["changes"])

    group = f"test-{uuid4().hex[:12]}"
    consumer = kafka_consumer(kafka_servers(), group=group)
    reader = KafkaReader(consumer, ingester, {source.topic: source for source in SOURCES})
    consumer.subscribe(list(reader.sources))
    deadline, quiet = time.monotonic() + 60, 0
    while quiet < 3 and time.monotonic() < deadline:
        quiet = 0 if reader.read_once() or not one("SELECT count(*) FROM facts") else quiet + 1
    consumer.close()

    stored = one("SELECT count(*) FROM facts")
    assert stored > 3000
    corrected = one("SELECT count(*) FROM facts WHERE reason IN ('corrected', 'withdrawn')")
    assert 0 < corrected < changes
    assert one("SELECT count(*) FROM quarantine WHERE failed = 'consistent'") == 0

    files = FileReader(object_client(), "bank-drops", ingester, {s.name: s for s in SOURCES})
    assert files.read_new() > 0
    assert one("SELECT count(*) FROM facts") == stored
    assert verify_facts(connection, signer.verifier) == []
