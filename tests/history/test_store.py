from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from capsule.database import Connection
from capsule.history import ConflictingFact, facts_as_of, latest_position, position_at
from capsule.signing import Signer
from tests.history.helpers import NOON, add, fact, minutes

pytestmark = pytest.mark.database


def amounts(connection: Connection, known: int, customer: str | None = None) -> list[str]:
    return [f.value["amount"] for f in facts_as_of(connection, minutes(60), known, customer)]


def test_a_correction_changes_the_present_but_not_the_past(
    connection: Connection, signer: Signer
) -> None:
    old = add(connection, signer, fact()).facts[0]
    new = add(connection, signer, fact(revision=2, value={"amount": "5000.00"})).facts[0]
    assert (new.reason, new.replaces) == ("corrected", old.fact_id)
    assert amounts(connection, old.position) == ["500.00"]
    assert amounts(connection, new.position) == ["5000.00"]


def test_a_withdrawn_fact_disappears_only_afterwards(
    connection: Connection, signer: Signer
) -> None:
    old = add(connection, signer, fact()).facts[0]
    gone = add(connection, signer, fact(revision=2, withdrawn=True)).facts[0]
    assert gone.reason == "withdrawn"
    assert amounts(connection, old.position) == ["500.00"]
    assert amounts(connection, gone.position) == []


def test_late_and_new_are_told_apart(connection: Connection, signer: Signer) -> None:
    now = datetime.now(UTC)
    late = fact("late", happened_at=now - timedelta(minutes=45))
    new = fact("new", happened_at=now)
    assert [f.reason for f in add(connection, signer, late, new).facts] == ["late", "new"]


def test_revisions_arriving_out_of_order(connection: Connection, signer: Signer) -> None:
    add(connection, signer, fact(revision=3, value={"amount": "3"}))
    late = add(connection, signer, fact(revision=2, value={"amount": "2"})).facts[0]
    assert amounts(connection, late.position) == ["3"]


def test_a_correction_can_move_a_fact(connection: Connection, signer: Signer) -> None:
    add(connection, signer, fact("customer"), fact("time"))
    moved = add(
        connection,
        signer,
        fact("customer", 2, customer_id="c2"),
        fact("time", 2, happened_at=minutes(90)),
    ).facts[-1]
    assert amounts(connection, moved.position, "c1") == []
    assert amounts(connection, moved.position, "c2") == ["500.00"]


def test_the_moment_itself_is_included(connection: Connection, signer: Signer) -> None:
    known = add(connection, signer, fact()).facts[0].position
    assert len(facts_as_of(connection, NOON, known)) == 1
    assert facts_as_of(connection, NOON - timedelta(microseconds=1), known) == []


def test_repeats_are_ignored(connection: Connection, signer: Signer) -> None:
    add(connection, signer, fact())
    again = add(connection, signer, fact(), fact("t2"))
    assert (len(again.facts), again.repeated) == (1, 1)
    assert again.facts[0].position == 2


def test_a_changed_repeat_is_refused_and_nothing_is_added(
    connection: Connection, signer: Signer
) -> None:
    add(connection, signer, fact())
    with pytest.raises(ConflictingFact, match="t1 revision 1"):
        add(connection, signer, fact("t2"), fact(value={"amount": "501.00"}))
    assert latest_position(connection) == 1


def test_values_that_cannot_be_hashed_are_refused(connection: Connection, signer: Signer) -> None:
    with pytest.raises(TypeError):
        add(connection, signer, fact(value={"amount": 1.5}))


def test_the_caller_cannot_choose_position_or_learned_time(connection: Connection) -> None:
    row = connection.execute(
        """
        INSERT INTO facts (position, kind, source_key, revision, customer_id, value,
                           happened_at, learned_at, reason, batch_hash, run_id)
        VALUES (99, 'k', 's', 1, 'c', '{}', now(), '2020-01-01Z', 'new', 'b', gen_random_uuid())
        RETURNING position, learned_at > now() - interval '1 minute'
        """
    ).fetchone()
    assert row == (1, True)


@pytest.mark.parametrize(
    "statement", ["UPDATE facts SET value = '{}'", "DELETE FROM facts", "TRUNCATE facts CASCADE"]
)
def test_history_cannot_be_changed(connection: Connection, signer: Signer, statement: str) -> None:
    add(connection, signer, fact())
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
        connection.execute(statement.encode())


def test_the_application_role_can_add_but_not_change(
    connection: Connection, signer: Signer
) -> None:
    connection.execute("GRANT USAGE ON SCHEMA public TO capsule_app")
    connection.execute("SET ROLE capsule_app")
    known = add(connection, signer, fact()).facts[0]
    assert position_at(connection, known.learned_at) == 1
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        connection.execute("DELETE FROM facts")
