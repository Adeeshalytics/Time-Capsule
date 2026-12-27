import json
from uuid import uuid4

import pytest

from capsule.database import Connection
from capsule.explain import as_text, explain
from capsule.features import refresh
from capsule.history import verify_facts
from capsule.ingest.pipeline import Ingester
from capsule.ingest.records import Message
from capsule.privacy import CustomerErased, Vault
from capsule.signing import Signer
from capsule.verify import verify_ledger
from tests.features.helpers import CONTEXT
from tests.impact.helpers import ALERTS, decide_alert
from tests.ingest.helpers import SOURCES, MemoryArchive

pytestmark = pytest.mark.database

CUSTOMERS = next(source for source in SOURCES if source.name == "customers")
PROFILE = {
    "profile_id": "p1",
    "customer_id": "C0001",
    "revision": 1,
    "updated_at": "2026-10-02T10:10:00Z",
    "name": "Nimali Perera",
    "phone": "+94700000123",
    "account_number": "000022709396",
    "segment": "retail",
}
SECRETS = ("Nimali", "94700000123", "22709396")


def test_after_erasure_nothing_is_readable_and_everything_verifies(
    connection: Connection, signer: Signer
) -> None:
    vault, archive = Vault(Vault.new_master_key()), MemoryArchive()
    ingester = Ingester(connection, archive, vault, signer, uuid4())
    ingester.ingest(CUSTOMERS, [Message(json.dumps(PROFILE).encode(), "t#1")])
    refresh(connection, CONTEXT)
    decision_id = decide_alert(connection, signer, ALERTS[0])
    row = connection.execute("SELECT value FROM facts").fetchone()
    assert row is not None
    assert vault.decrypt(connection, "C0001", row[0])["name"] == "Nimali Perera"
    assert not explain(connection, decision_id, signer.verifier).erased

    assert vault.erase(connection, "C0001")
    with pytest.raises(CustomerErased):
        vault.decrypt(connection, "C0001", row[0])
    verifier = signer.verifier
    assert verify_facts(connection, verifier) + verify_ledger(connection, verifier) == []
    explanation = explain(connection, decision_id, verifier)
    assert explanation.erased and explanation.genuine
    assert "erased" in as_text(explanation)

    everything = str(archive.__dict__)
    tables = connection.execute(
        "SELECT table_name FROM information_schema.tables"
        " WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
    ).fetchall()
    for (table,) in tables:
        everything += str(connection.execute(f"SELECT t::text FROM {table} t".encode()).fetchall())
    assert "segment" in everything
    assert not [secret for secret in SECRETS if secret in everything]


def test_an_erased_customer_stays_erased(connection: Connection, signer: Signer) -> None:
    """A repeat of the same record must not bring the data back under a new key."""
    vault, archive = Vault(Vault.new_master_key()), MemoryArchive()
    vault.erase(connection, "C0001")
    ingester = Ingester(connection, archive, vault, signer, uuid4())
    ingester.ingest(CUSTOMERS, [Message(json.dumps(PROFILE).encode(), "t#1")])
    held = str(connection.execute("SELECT quarantine::text FROM quarantine").fetchall())
    facts = connection.execute("SELECT count(*) FROM facts").fetchone()
    assert facts == (0,)
    assert not [secret for secret in SECRETS if secret in held + str(archive.__dict__)]
