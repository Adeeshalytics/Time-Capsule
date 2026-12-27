import re
from typing import Any
from uuid import uuid4

import pytest

from capsule.database import Connection
from capsule.history import verify_facts
from capsule.ingest.pipeline import Ingester, Outcome
from capsule.privacy import Vault
from capsule.signing import Signer
from tests.ingest.helpers import CUSTOMERS, MemoryArchive, customer, message

pytestmark = pytest.mark.database


@pytest.fixture
def ingester(connection: Connection, signer: Signer) -> Ingester:
    return Ingester(connection, MemoryArchive(), Vault(Vault.new_master_key()), signer, uuid4())


def held(connection: Connection) -> list[Any]:
    return connection.execute(
        "SELECT origin, failed, record IS NULL FROM quarantine ORDER BY origin"
    ).fetchall()


def test_nothing_personal_is_stored_in_the_clear(ingester: Ingester) -> None:
    messages = [message(1, customer()), message(2, customer(profile_id="p2", revision=0))]
    ingester.ingest(CUSTOMERS, messages)
    assert isinstance(ingester.archive, MemoryArchive)
    stored = b"".join(ingester.archive.batches.values()).decode()
    for table in ("facts", "quarantine", "batches", "customer_keys"):
        stored += str(ingester.connection.execute(f"SELECT t::text FROM {table} t").fetchall())
    assert "retail" in stored
    assert not re.search("Nimali|Perera|9477", stored)


def test_a_mixed_batch(ingester: Ingester) -> None:
    ingester.vault.erase(ingester.connection, "gone")
    outcome = ingester.ingest(
        CUSTOMERS,
        [
            message(1, customer()),
            message(2, customer()),
            message(3, customer(segment="business")),
            message(4, b"not json"),
            message(5, customer(updated_at="yesterday", profile_id="p5")),
            message(6, customer(customer_id="gone", profile_id="p6")),
        ],
    )
    assert outcome == Outcome(received=6, added=1, repeated=1, held=4)
    assert held(ingester.connection) == [
        ("test/3", "consistent", False),
        ("test/4", "readable", True),
        ("test/5", "well_formed", False),
        ("test/6", "customer_erased", True),
    ]
    assert isinstance(ingester.archive, MemoryArchive)
    assert list(ingester.archive.unreadable.values()) == [b"not json"]


def test_a_batch_with_nothing_readable(ingester: Ingester) -> None:
    assert ingester.ingest(CUSTOMERS, [message(1, b"{")]) == Outcome(1, 0, 0, 1)
    assert ingester.ingest(CUSTOMERS, []) == Outcome(0, 0, 0, 0)


STATEMENTS = ("customer_keys", "INTO facts", "fact_links", "quarantine", "batches")


class Killed(BaseException):
    pass


@pytest.mark.parametrize("before", [True, False], ids=["before", "after"])
@pytest.mark.parametrize("step", ["save_unreadable", "save_batch", *STATEMENTS, "finished"])
def test_a_crash_at_any_step_loses_and_repeats_nothing(
    ingester: Ingester, monkeypatch: pytest.MonkeyPatch, step: str, before: bool
) -> None:
    import psycopg

    messages = [
        message(1, customer()),
        message(2, b"not json"),
        message(3, customer(profile_id="p3", customer_id="c3", revision=0)),
        message(4, customer(profile_id="p4", customer_id="c4")),
    ]
    armed = True

    def crash_around(real: Any, matches: Any) -> Any:
        def call(*args: Any, **options: Any) -> Any:
            nonlocal armed
            if not (armed and matches(args)):
                return real(*args, **options)
            armed = False
            if not before:
                real(*args, **options)
            raise Killed

        return call

    with monkeypatch.context() as patch:
        if step in STATEMENTS:
            for owner in (psycopg.Cursor, psycopg.Connection):
                patch.setattr(
                    owner,
                    "execute",
                    crash_around(
                        owner.execute,
                        lambda args: "INSERT" in str(args[1]) and step in str(args[1]),
                    ),
                )
        elif step == "finished":
            patch.setattr(Ingester, "ingest", crash_around(Ingester.ingest, lambda args: True))
        else:
            real = getattr(ingester.archive, step)
            patch.setattr(ingester.archive, step, crash_around(real, lambda args: True))
        with pytest.raises(Killed):
            ingester.ingest(CUSTOMERS, messages)
    assert not armed

    ingester.ingest(CUSTOMERS, messages)
    keys = ingester.connection.execute("SELECT source_key FROM facts ORDER BY position").fetchall()
    assert keys == [("p1",), ("p4",)]
    assert [row[0] for row in held(ingester.connection)] == ["test/2", "test/3"]
    assert verify_facts(ingester.connection, ingester.signer.verifier) == []
    assert isinstance(ingester.archive, MemoryArchive)
    assert len(ingester.archive.batches) == 1
    name = ingester.connection.execute("SELECT DISTINCT batch_hash FROM facts").fetchall()
    assert [row[0] for row in name] == list(ingester.archive.batches)
