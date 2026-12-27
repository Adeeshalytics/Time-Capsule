import json
from collections.abc import Iterator
from itertools import batched
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from capsule.database import Connection
from capsule.history import facts_as_of, latest_position
from capsule.ingest.bank import SOURCES
from capsule.ingest.pipeline import Ingester, Outcome
from capsule.ingest.records import Message
from capsule.privacy import Vault
from capsule.quality.quarantine import CannotRelease, reject, release
from capsule.signing import Signer
from tests.history.helpers import minutes
from tests.ingest.helpers import MemoryArchive

pytestmark = pytest.mark.database

SAMPLES = Path(__file__).parents[2] / "samples"
BY_NAME = {source.name: source for source in SOURCES}
PAYMENTS = BY_NAME["transactions"]


@pytest.fixture
def ingester(connection: Connection, signer: Signer) -> Ingester:
    return Ingester(connection, MemoryArchive(), Vault(Vault.new_master_key()), signer, uuid4())


def payment(number: int, **changes: Any) -> Message:
    record = {
        "transaction_id": f"t{number}",
        "customer_id": "c1",
        "occurred_at": "2026-12-01T10:00:00Z",
        "amount": "10.00",
        "currency": "LKR",
        "amount_lkr": "10.00",
        "country": "LK",
    }
    return Message(json.dumps(record | changes).encode(), f"test/{number}")


def held_id(connection: Connection, origin: str) -> int:
    row = connection.execute("SELECT id FROM quarantine WHERE origin = %s", [origin]).fetchone()
    assert row is not None
    return int(row[0])


def test_the_bank_sample_holds_every_planted_error_and_nothing_else(ingester: Ingester) -> None:
    answers = json.loads((SAMPLES / "answers.json").read_text())["answers"]

    def lines(name: str) -> Iterator[Message]:
        with (SAMPLES / "before" / f"{name}.jsonl").open("rb") as file:
            for number, line in enumerate(file, start=1):
                yield Message(line, f"{name}#{number}")

    outcomes = [
        ingester.ingest(source, messages)
        for source in SOURCES
        for messages in batched(lines(source.name), 500)
    ]
    held = ingester.connection.execute(
        "SELECT source, record->>'transaction_id', failed FROM quarantine"
    ).fetchall()
    planted = [(bad["source"], bad["key"], bad["problem"]) for bad in answers["bad"]]
    assert sorted(held, key=str) == sorted(planted, key=str)
    assert sum(outcome.added for outcome in outcomes) == answers["goodBefore"]
    assert sum(outcome.repeated for outcome in outcomes) == answers["repeats"]


def test_a_batch_with_too_many_bad_records_stops(ingester: Ingester) -> None:
    messages = [payment(n, amount="-1" if n < 5 else "1") for n in range(100)]
    assert ingester.ingest(PAYMENTS, messages) == Outcome(100, 0, 0, 100)
    reasons = ingester.connection.execute(
        "SELECT failed, count(*), min(detail) FROM quarantine GROUP BY failed ORDER BY failed"
    ).fetchall()
    assert reasons == [
        ("amount", 5, "amount must be greater than 0"),
        ("batch", 95, "5 of 100 records in this batch failed"),
    ]


@pytest.mark.parametrize(("bad", "total"), [(1, 3), (4, 10), (5, 250)])
def test_a_few_bad_records_do_not_stop_the_batch(ingester: Ingester, bad: int, total: int) -> None:
    messages = [payment(n, currency="XYZ" if n < bad else "LKR") for n in range(total)]
    assert ingester.ingest(PAYMENTS, messages) == Outcome(total, total - bad, 0, bad)


def test_a_held_record_waits_even_if_sent_again(ingester: Ingester) -> None:
    stopped = [payment(n, amount="-1" if n < 5 else "1") for n in range(20)]
    ingester.ingest(PAYMENTS, stopped)
    assert ingester.ingest(PAYMENTS, stopped[10:]) == Outcome(10, 0, 10, 0)


def test_a_withdrawal_is_not_checked(ingester: Ingester) -> None:
    ingester.ingest(PAYMENTS, [payment(1)])
    gone = Message(payment(1, revision=2, withdrawn=True, amount=None).data, "test/gone")
    assert ingester.ingest(PAYMENTS, [gone]) == Outcome(1, 1, 0, 0)


def test_a_released_record_is_learned_when_released(ingester: Ingester) -> None:
    connection = ingester.connection
    ingester.ingest(PAYMENTS, [payment(1, currency="XYZ"), payment(2)])
    before = latest_position(connection)
    held = held_id(connection, "test/1")
    fact_id = _release(ingester, held)
    assert [f.source_key for f in facts_as_of(connection, minutes(0), before)] == ["t2"]
    now = facts_as_of(connection, minutes(0), latest_position(connection))
    assert fact_id in {f.fact_id for f in now}
    row = connection.execute(
        "SELECT f.learned_at > q.held_at, f.batch_hash = q.batch_hash, q.status, q.resolved_by"
        " FROM quarantine q JOIN facts f USING (fact_id)"
    ).fetchone()
    assert row == (True, True, "released", "asha")
    with pytest.raises(CannotRelease, match="already released"):
        _release(ingester, held)


def test_records_that_cannot_become_facts_cannot_be_released(ingester: Ingester) -> None:
    messages = [
        payment(1),
        Message(payment(1, amount="99.00").data, "test/conflict"),
        Message(b"{", "test/unreadable"),
        payment(4, occurred_at=None),
    ]
    ingester.ingest(PAYMENTS, messages)
    for origin, why in [
        ("test/conflict", "already stored"),
        ("test/unreadable", "not kept"),
        ("test/4", "occurred_at"),
    ]:
        held = held_id(ingester.connection, origin)
        with pytest.raises(CannotRelease, match=why):
            _release(ingester, held)
        reject(ingester.connection, held, by="asha", note="bank will resend")
    assert latest_position(ingester.connection) == 1


def _release(ingester: Ingester, held: int) -> UUID:
    return release(
        ingester.connection,
        held,
        sources=BY_NAME,
        by="asha",
        note="confirmed with the bank",
        run_id=uuid4(),
        signer=ingester.signer,
    )
