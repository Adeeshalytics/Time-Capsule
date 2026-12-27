from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from cryptography.exceptions import InvalidTag

from capsule.database import Connection
from capsule.privacy import CustomerErased, Vault, is_encrypted

pytestmark = pytest.mark.database

PERSONAL = {"name", "phone"}
RECORD = {"name": "Nimali Perera", "phone": "+94 77 000 0000", "segment": "retail"}


@pytest.fixture
def vault() -> Vault:
    return Vault(Vault.new_master_key())


def test_only_personal_fields_are_hidden_and_they_come_back(
    connection: Connection, vault: Vault
) -> None:
    hidden = vault.encrypt(connection, "c1", RECORD, PERSONAL)
    assert is_encrypted(hidden["name"]) and is_encrypted(hidden["phone"])
    assert hidden["segment"] == "retail"
    assert "Nimali" not in str(hidden)
    assert vault.decrypt(connection, "c1", hidden) == RECORD


def test_repeats_match_but_customers_and_fields_do_not(
    connection: Connection, vault: Vault
) -> None:
    same = {"name": "A", "phone": "A"}
    first = vault.encrypt(connection, "c1", same, PERSONAL)
    assert vault.encrypt(connection, "c1", same, PERSONAL) == first
    assert vault.encrypt(connection, "c2", same, PERSONAL)["name"] != first["name"]
    assert first["name"] != first["phone"]


def test_missing_values_stay_missing(connection: Connection, vault: Vault) -> None:
    assert vault.encrypt(connection, "c1", {"name": None}, PERSONAL) == {"name": None}


def test_a_value_cannot_be_moved_to_another_customer_or_field(
    connection: Connection, vault: Vault
) -> None:
    hidden = vault.encrypt(connection, "c1", RECORD, PERSONAL)
    vault.encrypt(connection, "c2", RECORD, PERSONAL)
    with pytest.raises(InvalidTag):
        vault.decrypt(connection, "c2", hidden)
    with pytest.raises(InvalidTag):
        vault.decrypt(connection, "c1", {"name": hidden["phone"]})


def test_erasure_is_final(connection: Connection, vault: Vault) -> None:
    hidden = vault.encrypt(connection, "c1", RECORD, PERSONAL)
    assert vault.erase(connection, "c1") is True
    assert vault.erase(connection, "c1") is False
    with pytest.raises(CustomerErased):
        vault.decrypt(connection, "c1", hidden)
    with pytest.raises(CustomerErased):
        vault.encrypt(connection, "c1", RECORD, PERSONAL)
    for change in [
        "UPDATE customer_keys SET wrapped_key = 'x', destroyed_at = NULL",
        "DELETE FROM customer_keys",
    ]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(change.encode())


def test_a_customer_can_be_erased_before_any_data_arrives(
    connection: Connection, vault: Vault
) -> None:
    assert vault.erase(connection, "c1") is True
    with pytest.raises(CustomerErased):
        vault.encrypt(connection, "c1", RECORD, PERSONAL)


def test_the_database_alone_cannot_unlock_a_key(connection: Connection, vault: Vault) -> None:
    hidden = vault.encrypt(connection, "c1", RECORD, PERSONAL)
    with pytest.raises(InvalidTag):
        Vault(Vault.new_master_key()).decrypt(connection, "c1", hidden)


def test_erasure_waits_for_data_being_added(fresh_url: str, vault: Vault) -> None:
    with (
        psycopg.connect(fresh_url) as writer,
        psycopg.connect(fresh_url, autocommit=True) as eraser,
        ThreadPoolExecutor(1) as pool,
    ):
        vault.encrypt(writer, "c1", RECORD, PERSONAL)
        erased = pool.submit(vault.erase, eraser, "c1")
        with pytest.raises(TimeoutError):
            erased.result(timeout=0.5)
        writer.commit()
        assert erased.result(timeout=5) is True
