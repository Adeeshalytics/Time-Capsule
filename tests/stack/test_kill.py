import base64
import json
import random
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from confluent_kafka import Producer

from capsule.history import verify_facts
from capsule.privacy import Vault
from capsule.settings import kafka_servers
from capsule.signing import Signer

pytestmark = [pytest.mark.database, pytest.mark.kafka]

PAYMENTS = 3000
KILLS = 5


def test_killing_the_ingester_loses_and_repeats_nothing(fresh_url: str, signer: Signer) -> None:
    topic = f"test.payments.{uuid4().hex[:12]}"
    producer = Producer({"bootstrap.servers": kafka_servers()})
    for number in range(PAYMENTS):
        payment = {
            "payment_id": f"p{number}",
            "customer_id": f"c{number % 20}",
            "paid_at": "2026-12-01T10:00:00Z",
            "amount": "10.00",
            "payer": "Nimali Perera",
        }
        producer.produce(topic, json.dumps(payment).encode())
        producer.poll(0)
    assert producer.flush(30) == 0

    keys = [Vault.new_master_key(), signer.key.private_bytes_raw()]
    command = [sys.executable, "-m", "tests.stack.ingest_worker", fresh_url, topic]
    command += [base64.b64encode(key).decode() for key in keys]
    root = Path(__file__).parents[2]
    chance = random.Random(1042)

    with psycopg.connect(fresh_url, autocommit=True) as connection:

        def stored() -> int:
            row = connection.execute("SELECT count(*) FROM facts").fetchone()
            assert row is not None
            return int(row[0])

        def wait_for(target: int, worker: subprocess.Popen[bytes]) -> None:
            deadline = time.monotonic() + 60
            while stored() < target:
                assert worker.poll() is None, "the ingester stopped by itself"
                assert time.monotonic() < deadline, f"stuck at {stored()} of {PAYMENTS}"
                time.sleep(0.02)

        stopped_at = []
        for attempt in range(KILLS + 1):
            with subprocess.Popen(command, cwd=root) as worker:
                try:
                    if attempt == KILLS:
                        wait_for(PAYMENTS, worker)
                    else:
                        wait_for(stored() + 1, worker)
                        time.sleep(chance.random() * 0.2)
                finally:
                    worker.kill()
            stopped_at.append(stored())

        assert stopped_at[0] < PAYMENTS, "the first kill came too late to prove anything"
        assert stopped_at[-1] == PAYMENTS
        distinct = connection.execute("SELECT count(DISTINCT source_key) FROM facts").fetchone()
        assert distinct == (PAYMENTS,)
        assert connection.execute("SELECT count(*) FROM quarantine").fetchone() == (0,)
        assert verify_facts(connection, signer.verifier) == []
