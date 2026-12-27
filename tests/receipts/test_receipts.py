from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest

from capsule.database import Connection
from capsule.features import FeatureValue, calculate, refresh, register
from capsule.receipts import (
    DecisionInput,
    DecisionRefused,
    Receipt,
    StoredValues,
    Unexplained,
    UnknownFeature,
    record_decision,
    serve,
)
from capsule.receipts.ledger import is_genuine
from capsule.receipts.serve import explained
from capsule.signing import Signer
from tests.features.helpers import CONTEXT
from tests.history.helpers import add, fact

pytestmark = pytest.mark.database

NAMES = sorted(CONTEXT.features)


@pytest.fixture
def ready(connection: Connection, signer: Signer) -> Connection:
    """One customer with a recent payment and no phone on record."""
    now = datetime.now(UTC)
    payment = {"amount_lkr": "500.00", "country": "LK"}
    add(connection, signer, fact("t1", happened_at=now - timedelta(minutes=5), value=payment))
    refresh(connection, CONTEXT)
    return connection


def ask(connection: Connection, signer: Signer, caller: str = "fraud-agent") -> Receipt:
    return serve(
        connection,
        CONTEXT,
        StoredValues(),
        signer,
        caller=caller,
        case_id="case-1",
        step="triage",
        customer_id="c1",
    )


def decision(*receipts: UUID, case_id: str = "case-1") -> DecisionInput:
    return DecisionInput(
        case_id=case_id,
        outcome="cleared",
        reason="nothing unusual",
        receipt_ids=receipts,
        agent="fraud-triage",
        agent_version="1.0.0",
        model="rules",
        prompt_hash="none",
        code_version="test",
    )


def test_what_is_served_is_what_the_receipt_says(ready: Connection, signer: Signer) -> None:
    receipt = ask(ready, signer)
    values = {item.name: (item.status, item.value) for item in receipt.items}
    assert values == {
        "avg_amount_30d": ("served", "500.00"),
        "countries_7d": ("served", "1"),
        "new_device": ("missing", None),
        "txn_count_24h": ("served", "1"),
    }
    row = ready.execute("SELECT body FROM ledger WHERE id = %s", [receipt.id]).fetchone()
    assert row is not None
    signed = {item["name"]: (item["status"], item["value"]) for item in row[0]["features"]}
    assert signed == values
    assert is_genuine(ready, receipt.id, signer.verifier)


def test_an_old_value_is_reported_but_not_served(connection: Connection, signer: Signer) -> None:
    add(connection, signer, fact("t1"))
    hashes = register(connection, CONTEXT)
    calculate(connection, hashes, ["c1"], datetime.now(UTC) - timedelta(minutes=17), 1)
    items = {item.name: item for item in ask(connection, signer).items}
    old = items["txn_count_24h"]
    assert (old.status, old.value) == ("too_old", None)
    assert old.age_seconds is not None and old.age_seconds >= 16 * 60


def test_a_caller_without_access_gets_names_only(ready: Connection, signer: Signer) -> None:
    receipt = ask(ready, signer, caller="auditor")
    assert {(i.status, i.value, i.value_id) for i in receipt.items} == {("hidden", None, None)}


def test_an_unknown_customer_still_gets_a_receipt(connection: Connection, signer: Signer) -> None:
    assert {item.status for item in ask(connection, signer).items} == {"missing"}


def test_an_unknown_feature_is_refused(ready: Connection, signer: Signer) -> None:
    with pytest.raises(UnknownFeature, match="shoe_size"):
        serve(
            ready,
            CONTEXT,
            StoredValues(),
            signer,
            caller="fraud-agent",
            case_id="case-1",
            step="triage",
            customer_id="c1",
            features=["shoe_size"],
        )


@pytest.mark.parametrize("table", ["ledger", "receipts", "receipt_items"])
def test_nothing_is_served_if_the_receipt_cannot_be_stored(
    ready: Connection, signer: Signer, table: str
) -> None:
    ready.execute(f"ALTER TABLE {table} ADD CHECK (false) NOT VALID".encode())
    with pytest.raises(psycopg.errors.CheckViolation):
        ask(ready, signer)
    assert ready.execute("SELECT count(*) FROM ledger").fetchone() == (0,)


def test_an_unexplained_online_value_is_refused(ready: Connection) -> None:
    hashes: Mapping[str, str] = register(ready, CONTEXT)
    found: dict[str, FeatureValue] = StoredValues().latest(ready, "c1", hashes)
    count = found["txn_count_24h"]
    assert explained(ready, {"txn_count_24h": (count.value, count.id)}) == {"txn_count_24h": count}
    for wrong in [("99", count.id), (count.value, uuid4())]:
        with pytest.raises(Unexplained):
            explained(ready, {"txn_count_24h": wrong})
    with pytest.raises(Unexplained):
        explained(ready, {"countries_7d": (count.value, count.id)})


def test_a_decision_needs_its_own_valid_receipt(ready: Connection, signer: Signer) -> None:
    receipt = ask(ready, signer)
    decision_id, _ = record_decision(
        ready, signer, caller="fraud-agent", decision=decision(receipt.id)
    )
    assert is_genuine(ready, decision_id, signer.verifier)
    for caller, wrong in [
        ("fraud-agent", decision()),
        ("fraud-agent", decision(uuid4())),
        ("fraud-agent", decision(receipt.id, case_id="case-2")),
        ("someone-else", decision(receipt.id)),
    ]:
        with pytest.raises(DecisionRefused):
            record_decision(ready, signer, caller=caller, decision=wrong)


def test_a_decision_on_an_edited_receipt_is_refused(ready: Connection, signer: Signer) -> None:
    receipt = ask(ready, signer)
    ready.execute("ALTER TABLE ledger DISABLE TRIGGER USER")
    ready.execute("UPDATE ledger SET body = jsonb_set(body, '{step}', '\"other\"')")
    with pytest.raises(DecisionRefused, match="was changed"):
        record_decision(ready, signer, caller="fraud-agent", decision=decision(receipt.id))


def test_a_receipt_from_another_signer_is_refused(ready: Connection, signer: Signer) -> None:
    receipt = ask(ready, Signer.generate())
    with pytest.raises(DecisionRefused, match="was changed"):
        record_decision(ready, signer, caller="fraud-agent", decision=decision(receipt.id))


def test_repeated_receipt_ids_count_once(ready: Connection, signer: Signer) -> None:
    receipt = ask(ready, signer)
    doubled = replace(decision(receipt.id), receipt_ids=[receipt.id, receipt.id])
    record_decision(ready, signer, caller="fraud-agent", decision=doubled)
    assert ready.execute("SELECT count(*) FROM decision_receipts").fetchone() == (1,)
