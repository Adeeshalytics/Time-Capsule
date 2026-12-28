from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from capsule.database import Connection
from capsule.explain import Cause, Explanation, FeatureAnswer, NoSuchDecision, explain
from capsule.features import refresh
from capsule.history import NewFact
from capsule.receipts import StoredValues, record_decision, serve
from capsule.signing import Signer
from tests.features.helpers import CONTEXT
from tests.history.helpers import add, fact
from tests.receipts.test_receipts import decision

pytestmark = pytest.mark.database


def ago(minutes: int) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


def payment(key: str, minutes: int, amount: str = "500.00", **changes: Any) -> NewFact:
    value = {"amount_lkr": amount, "country": "LK"}
    return fact(key, happened_at=ago(minutes), value=value, **changes)


def store_time(connection: Connection) -> datetime:
    row = connection.execute("SELECT store_now()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def payment_now(connection: Connection, key: str) -> NewFact:
    """Timed by the store's clock, so it is certain to follow everything already stored."""
    value = {"amount_lkr": "90.00", "country": "LK"}
    return fact(key, happened_at=store_time(connection), value=value)


def phone(key: str, minutes: int, device: str) -> NewFact:
    return fact(key, kind="devices", happened_at=ago(minutes), value={"device_id": device})


def ask(connection: Connection, signer: Signer) -> UUID:
    return serve(
        connection,
        CONTEXT,
        StoredValues(),
        signer,
        caller="fraud-agent",
        case_id="case-1",
        step="triage",
        customer_id="c1",
    ).id


def conclude(connection: Connection, signer: Signer, receipt_id: UUID) -> UUID:
    return record_decision(connection, signer, caller="fraud-agent", decision=decision(receipt_id))[
        0
    ]


def decide(connection: Connection, signer: Signer) -> UUID:
    return conclude(connection, signer, ask(connection, signer))


def answers(explanation: Explanation) -> dict[str, FeatureAnswer]:
    return {answer.name: answer for answer in explanation.features}


@pytest.fixture
def ready(connection: Connection, signer: Signer) -> Connection:
    """A customer with two payments and a phone they have used for days."""
    add(connection, signer, payment("t1", 60), payment("t2", 50, "700.00"), phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    return connection


def test_a_late_phone_record(ready: Connection, signer: Signer) -> None:
    decision_id = decide(ready, signer)
    late = add(ready, signer, phone("d2", 30, "b")).facts[0]
    explanation = explain(ready, decision_id, signer.verifier)
    device = answers(explanation)["new_device"]
    assert (device.served, device.known, device.true) == ("false", "false", "true")
    assert device.causes == [Cause.LATE_DATA]
    assert [f.fact_id for f in device.facts] == [late.fact_id]
    assert explanation.genuine
    assert answers(explanation)["txn_count_24h"].causes == []


def test_a_fact_stored_before_the_decision_but_not_calculated(
    ready: Connection, signer: Signer
) -> None:
    add(ready, signer, phone("d2", 30, "b"))
    device = answers(explain(ready, decide(ready, signer), signer.verifier))["new_device"]
    assert (device.served, device.known, device.true) == ("false", "true", "true")
    assert device.causes == [Cause.SLOW_PIPELINE]


def test_a_corrected_and_a_withdrawn_payment(ready: Connection, signer: Signer) -> None:
    decision_id = decide(ready, signer)
    changes = add(
        ready,
        signer,
        payment("t1", 60, "5000.00", revision=2),
        payment("t2", 50, revision=2, withdrawn=True),
    ).facts
    found = answers(explain(ready, decision_id, signer.verifier))
    average, count = found["avg_amount_30d"], found["txn_count_24h"]
    assert (average.known, average.true) == ("600.00", "5000.00")
    assert [f.fact_id for f in average.facts] == [f.fact_id for f in changes]
    assert (count.known, count.true) == ("2", "1")


def test_harmless_changes_leave_all_three_answers_equal(ready: Connection, signer: Signer) -> None:
    decision_id = decide(ready, signer)
    add(ready, signer, payment("t9", 60 * 24 * 40), payment("x1", 5, customer_id="c2"))
    for answer in explain(ready, decision_id, signer.verifier).features:
        assert answer.served == answer.known == answer.true
        assert (answer.causes, answer.facts) == ([], [])


def test_events_after_the_decision_do_not_count(ready: Connection, signer: Signer) -> None:
    decision_id = decide(ready, signer)
    add(ready, signer, payment("later", -5))
    count = answers(explain(ready, decision_id, signer.verifier))["txn_count_24h"]
    assert count.true == "2"


def test_an_edited_receipt_is_reported(ready: Connection, signer: Signer) -> None:
    decision_id = decide(ready, signer)
    ready.execute("ALTER TABLE ledger DISABLE TRIGGER USER")
    ready.execute(
        "UPDATE ledger SET body = jsonb_set(body, '{step}', '\"x\"') WHERE kind = 'receipt'"
    )
    assert not explain(ready, decision_id, signer.verifier).genuine


def test_an_unknown_decision(connection: Connection, signer: Signer) -> None:
    with pytest.raises(NoSuchDecision):
        explain(connection, uuid4(), signer.verifier)


def test_a_decision_that_waited_for_approval(ready: Connection, signer: Signer) -> None:
    """The agent chose from what it was given, whenever a person approved it."""
    receipt_id = ask(ready, signer)
    late = add(ready, signer, phone("d2", 30, "b"), payment_now(ready, "t3")).facts[0]
    refresh(ready, CONTEXT)
    explanation = explain(ready, conclude(ready, signer, receipt_id), signer.verifier)
    device, count = (answers(explanation)[name] for name in ("new_device", "txn_count_24h"))
    assert (device.known, device.true, device.causes) == ("false", "true", [Cause.LATE_DATA])
    assert [f.fact_id for f in device.facts] == [late.fact_id]
    assert explanation.known_up_to == late.position - 1
    assert (count.known, count.true, count.causes) == ("2", "2", [])
