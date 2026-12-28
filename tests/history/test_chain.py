import psycopg
import pytest

from capsule.database import Connection
from capsule.history import verify_facts
from capsule.signing import Signer, Verifier
from tests.history.helpers import add, fact

pytestmark = pytest.mark.database


@pytest.fixture
def history(connection: Connection, signer: Signer) -> Connection:
    """Three signed batches, with the append-only guard off as a database owner could do."""
    for batch in range(3):
        add(connection, signer, fact(f"{batch}-a"), fact(f"{batch}-b"))
    connection.execute("ALTER TABLE facts DISABLE TRIGGER USER")
    connection.execute("ALTER TABLE fact_links DISABLE TRIGGER USER")
    return connection


def test_an_untouched_history_is_intact(history: Connection, signer: Signer) -> None:
    assert verify_facts(history, signer.verifier) == []


@pytest.mark.parametrize(
    "change",
    [
        'UPDATE facts SET value = \'{"amount": "1"}\' WHERE position = 3',
        "UPDATE facts SET happened_at = happened_at + interval '1 microsecond' WHERE position = 3",
        "UPDATE facts SET learned_at = learned_at - interval '1 microsecond' WHERE position = 3",
        "UPDATE facts SET customer_id = 'c9' WHERE position = 3",
        "UPDATE facts SET kind = 'devices' WHERE position = 3",
        "UPDATE facts SET source_key = 'x' WHERE position = 3",
        "UPDATE facts SET revision = 2 WHERE position = 3",
        "UPDATE facts SET reason = 'new' WHERE position = 3",
        "UPDATE facts SET batch_hash = 'x' WHERE position = 3",
        "UPDATE facts SET run_id = gen_random_uuid() WHERE position = 3",
        "UPDATE facts SET fact_id = gen_random_uuid() WHERE position = 3",
        "UPDATE facts SET replaces = (SELECT fact_id FROM facts WHERE position = 1)"
        " WHERE position = 3",
        "DELETE FROM facts WHERE position = 3",
        "DELETE FROM fact_links WHERE link = 2",
        "DELETE FROM fact_links WHERE link = 3",
        "UPDATE fact_links SET facts_hash = 'x' WHERE link = 2",
        "UPDATE fact_links SET previous_hash = 'x' WHERE link = 2",
        "UPDATE fact_links SET hash = 'x' WHERE link = 3",
        "UPDATE fact_links SET signature = 'x' WHERE link = 2",
        "UPDATE fact_links SET key_id = 'x' WHERE link = 2",
    ],
)
def test_any_edit_is_found(history: Connection, signer: Signer, change: str) -> None:
    assert history.execute(change.encode()).rowcount == 1
    assert verify_facts(history, signer.verifier) != []


def test_an_unsigned_fact_is_found(history: Connection, signer: Signer) -> None:
    history.execute(
        "INSERT INTO facts SELECT 7, gen_random_uuid(), kind, 'forged', 1, customer_id, value,"
        " happened_at, now() + interval '1 hour', NULL, 'new', batch_hash, run_id"
        " FROM facts WHERE position = 1"
    )
    assert verify_facts(history, signer.verifier) == ["1 facts after position 6 are not signed"]


def test_a_chain_rebuilt_with_another_key_is_found(connection: Connection, signer: Signer) -> None:
    add(connection, Signer.generate(), fact())
    assert verify_facts(connection, signer.verifier) == ["link 1: the signature is not valid"]


@pytest.mark.parametrize("position", [0, -5])
def test_a_forged_fact_before_the_first_one_is_found(
    history: Connection, signer: Signer, position: int
) -> None:
    """It would count towards every past answer, because it comes before any cut-off."""
    history.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS facts_position_check")
    history.execute(
        "INSERT INTO facts SELECT %s, gen_random_uuid(), kind, 'forged', 1, customer_id, value,"
        " happened_at, learned_at - interval '1 hour', NULL, 'new', batch_hash, run_id"
        " FROM facts WHERE position = 1",
        [position],
    )
    assert verify_facts(history, signer.verifier) == ["1 facts before position 1 are not signed"]


def test_records_arriving_during_the_check_are_not_reported(
    connection: Connection, fresh_url: str, signer: Signer
) -> None:
    add(connection, signer, fact("a"))

    class Busy(Verifier):
        def accepts(self, key_id: str, purpose: str, digest: str, signature: bytes) -> bool:
            with psycopg.connect(fresh_url, autocommit=True) as writer:
                add(writer, signer, fact("b"))
            return super().accepts(key_id, purpose, digest, signature)

    assert verify_facts(connection, Busy(signer.verifier.keys)) == []
