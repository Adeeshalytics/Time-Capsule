from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest

from capsule.database import Connection
from capsule.features import refresh
from capsule.history import verify_facts
from capsule.signing import Signer
from capsule.verify import anchor, check_anchors, verify_ledger
from tests.explain.test_explain import decide, payment, phone
from tests.features.helpers import CONTEXT
from tests.history.helpers import add

pytestmark = pytest.mark.database


@dataclass
class MemoryAnchors:
    saved: dict[str, bytes] = field(default_factory=dict)

    def save(self, name: str, data: bytes) -> None:
        self.saved[name] = data

    def read_all(self) -> Iterator[tuple[str, bytes]]:
        yield from self.saved.items()


@pytest.fixture
def decided(connection: Connection, signer: Signer) -> Connection:
    add(connection, signer, payment("t1", 60), payment("t2", 50, "700.00"), phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    decide(connection, signer)
    decide(connection, signer)
    return connection


def everything(connection: Connection, signer: Signer) -> list[str]:
    verifier = signer.verifier
    return verify_facts(connection, verifier) + verify_ledger(connection, verifier)


def test_an_untouched_store_is_intact(decided: Connection, signer: Signer) -> None:
    assert everything(decided, signer) == []


def test_facts_arriving_later_raise_no_alarm(decided: Connection, signer: Signer) -> None:
    """Neither those after the decision nor those between calculating and serving."""
    add(decided, signer, phone("d2", 30, "b"), payment("t1", 60, "9.00", revision=2))
    decide(decided, signer)
    add(decided, signer, payment("t3", 5))
    refresh(decided, CONTEXT)
    assert everything(decided, signer) == []


EDITS = {
    "receipt value": "UPDATE ledger SET body = jsonb_set(body, '{features,0,value}', '\"1\"')"
    " WHERE number = 1",
    "decision outcome": "UPDATE ledger SET body = jsonb_set(body, '{outcome}', '\"blocked\"')"
    " WHERE number = 2",
    "signature": "UPDATE ledger SET signature = set_byte(signature, 0, 1 # get_byte(signature, 0))"
    " WHERE number = 1",
    "entry removed": "DELETE FROM ledger WHERE number = 2",
    "entries swapped": "UPDATE ledger SET number = 5 - number WHERE number IN (2, 3)",
    "decision copy": "UPDATE decisions SET outcome = 'blocked'",
    "decision time": "UPDATE decisions SET decided_at = decided_at - interval '1 hour'",
    "receipt owner": "UPDATE receipts SET customer_id = 'c2'",
    "item status": "UPDATE receipt_items SET status = 'missing' WHERE name = 'new_device'",
    "item removed": "DELETE FROM receipt_items WHERE name = 'new_device'",
    "receipt unlinked": "DELETE FROM decision_receipts",
    "calculated value": "UPDATE feature_values SET value = '7' WHERE feature = 'txn_count_24h'",
    "value's cut-off": "UPDATE feature_values SET known_up_to = 1",
    "value's inputs": "DELETE FROM feature_inputs",
    "formula": "UPDATE feature_definitions SET query = replace(query, '1440', '9999')",
    "fact contents": "UPDATE facts SET value = jsonb_set(value, '{amount_lkr}', '\"1.00\"')"
    " WHERE source_key = 't1'",
    "fact learned time": "UPDATE facts SET learned_at = learned_at - interval '1 day'"
    " WHERE source_key = 'd1'",
    "fact removed": "DELETE FROM facts WHERE source_key = 't2'",
}


@pytest.mark.parametrize("edit", EDITS.values(), ids=EDITS.keys())
def test_every_edit_is_found(decided: Connection, signer: Signer, edit: str) -> None:
    with decided.transaction():
        # What an administrator could do, with triggers and foreign keys switched off.
        decided.execute("SET LOCAL session_replication_role = replica")
        if "number = 5" in edit:
            decided.execute("ALTER TABLE ledger DROP CONSTRAINT ledger_pkey CASCADE")
        assert decided.execute(edit.encode()).rowcount > 0
    assert everything(decided, signer) != []


def test_a_receipt_signed_with_a_value_nobody_calculated(
    decided: Connection, signer: Signer
) -> None:
    """The chain is perfect here. Only rebuilding the value finds the problem."""
    with decided.transaction():
        decided.execute("SET LOCAL session_replication_role = replica")
        decided.execute("UPDATE feature_values SET value = '7' WHERE feature = 'txn_count_24h'")
    decide(decided, signer)
    problems = verify_ledger(decided, signer.verifier)
    assert any("was 7 but history gives 2" in problem for problem in problems)


def cut_off_the_end(connection: Connection) -> None:
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        for table in ("decision_receipts", "decisions", "receipt_items", "receipts", "ledger"):
            connection.execute(f"DELETE FROM {table}".encode())


def test_an_anchor_shows_that_the_newest_entries_were_removed(
    decided: Connection, signer: Signer
) -> None:
    anchors = MemoryAnchors()
    anchor(decided, anchors, signer)
    decide(decided, signer)
    assert check_anchors(decided, anchors, signer.verifier) == (1, [])
    cut_off_the_end(decided)
    assert everything(decided, signer) == [], "the chain alone cannot tell"
    assert "entry 4 was removed" in check_anchors(decided, anchors, signer.verifier)[1][0]


def test_an_anchor_shows_that_the_chain_was_rebuilt_with_the_real_key(
    decided: Connection, signer: Signer
) -> None:
    anchors = MemoryAnchors()
    anchor(decided, anchors, signer)
    cut_off_the_end(decided)
    decide(decided, signer)
    decide(decided, signer)
    assert everything(decided, signer) == [], "the chain alone cannot tell"
    assert "rewritten" in check_anchors(decided, anchors, signer.verifier)[1][0]


def test_a_forged_anchor_is_found(decided: Connection, signer: Signer) -> None:
    anchors = MemoryAnchors()
    anchor(decided, anchors, Signer.generate())
    assert "signature" in check_anchors(decided, anchors, signer.verifier)[1][0]


def rename_store(connection: Connection) -> None:
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute("UPDATE store_identity SET id = gen_random_uuid()")


def test_renaming_the_store_does_not_hide_its_anchors(decided: Connection, signer: Signer) -> None:
    """The name is in the database being checked, so it cannot decide which anchors count."""
    anchors = MemoryAnchors()
    anchor(decided, anchors, signer)
    cut_off_the_end(decided)
    rename_store(decided)
    checked, problems = check_anchors(decided, anchors, signer.verifier)
    assert checked == 1
    assert "saved for another store" in problems[0]
    assert "entry 4 was removed" in problems[1]


def test_another_store_in_the_same_bucket_is_left_alone(
    decided: Connection, signer: Signer
) -> None:
    anchors = MemoryAnchors()
    anchor(decided, anchors, Signer.generate())
    rename_store(decided)
    assert check_anchors(decided, anchors, signer.verifier) == (0, [])
