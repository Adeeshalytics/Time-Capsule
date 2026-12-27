from dataclasses import replace

import psycopg
import pytest

from capsule.database import Connection
from capsule.features import newest, refresh, register
from capsule.features.feast import FeastValues
from capsule.signing import Signer
from tests.features.helpers import CONTEXT
from tests.history.helpers import add, fact
from tests.ingest.helpers import ROOT

pytestmark = pytest.mark.database


@pytest.fixture
def feast(fresh_url: str) -> FeastValues:
    with psycopg.connect(fresh_url, autocommit=True) as connection:
        connection.execute("DROP SCHEMA IF EXISTS feast CASCADE")
        connection.execute("CREATE SCHEMA feast")
    return FeastValues.open(fresh_url, CONTEXT, ROOT / "generated")


def test_feast_serves_the_newest_values(
    connection: Connection, signer: Signer, feast: FeastValues
) -> None:
    hashes = register(connection, CONTEXT)
    names = hashes.keys()
    phone = replace(fact("d1"), kind="devices", value={"device_id": "a"})
    payment = {"amount_lkr": "500.00", "country": "LK"}
    add(connection, signer, fact("t1", value=payment), fact("t2", customer_id="c2"), phone)
    assert feast.read("c1", names) == {}

    refresh(connection, CONTEXT)
    assert feast.load_new(connection, hashes) == 8
    assert feast.load_new(connection, hashes) == 0
    for customer in ("c1", "c2"):
        served = feast.read(customer, names)
        stored = newest(connection, customer, hashes.values())
        assert {n: (o.value, o.value_id) for n, o in served.items()} == {
            n: (v.value, v.id) for n, v in stored.items()
        }
    assert feast.read("c2", names)["new_device"].value is None

    add(connection, signer, fact("t3", value=payment | {"country": "SG"}))
    refresh(connection, CONTEXT)
    assert feast.read("c1", names)["countries_7d"].value != "2"
    assert feast.load_new(connection, hashes) == 4


def test_a_load_that_fails_is_sent_again(
    connection: Connection, signer: Signer, feast: FeastValues, monkeypatch: pytest.MonkeyPatch
) -> None:
    hashes = register(connection, CONTEXT)
    add(connection, signer, fact("t1"))
    refresh(connection, CONTEXT)
    with monkeypatch.context() as patch:

        def fail(*_: object, **__: object) -> None:
            raise ConnectionError

        patch.setattr(feast.store, "write_to_online_store", fail)
        with pytest.raises(ConnectionError):
            feast.load_new(connection, hashes)
    assert feast.load_new(connection, hashes) == 4
