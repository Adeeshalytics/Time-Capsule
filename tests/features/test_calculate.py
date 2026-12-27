from datetime import timedelta

import pytest

from capsule.database import Connection
from capsule.features import calculate, newest, rebuild, recalculate, refresh, register
from capsule.history import latest_position
from capsule.signing import Signer
from tests.features.helpers import ANSWERS, AS_OF, CONTEXT, expected_values, ingest_sample
from tests.history.helpers import NOON, add, fact, minutes

pytestmark = pytest.mark.database


def device(key: str, minute: int, phone: str = "a") -> object:
    return fact(key, kind="devices", happened_at=minutes(minute), value={"device_id": phone})


def test_the_whole_sample_matches_an_independent_calculation(
    connection: Connection, signer: Signer
) -> None:
    hashes = register(connection, CONTEXT)
    ingest_sample(connection, signer, "before")
    before = latest_position(connection)
    customers = sorted(expected_values("before"))
    assert len(customers) == 200
    stored = calculate(connection, hashes, customers, AS_OF, before)

    def values(position: int) -> dict[str, dict[str, str | None]]:
        return {
            customer: {
                name: recalculate(connection, definition, customer, AS_OF, position).value
                for name, definition in hashes.items()
            }
            for customer in customers
        }

    old = values(before)
    assert old == expected_values("before")
    ingest_sample(connection, signer, "after")
    new = values(latest_position(connection))
    assert new == expected_values("before", "after")

    # Late facts changed nothing about what was known, and exactly the planted features now.
    for value in stored:
        rebuilt = rebuild(connection, value)
        assert rebuilt.value == value.value == old[value.customer_id][value.feature]
    for change in ANSWERS["answers"]["changes"]:
        customer = change["customerId"]
        changed = {name for name in hashes if old[customer][name] != new[customer][name]}
        assert changed == set(change["features"]), change["plant"]


def test_nothing_to_calculate_from_is_missing_not_zero(
    connection: Connection, signer: Signer
) -> None:
    hashes = register(connection, CONTEXT)
    add(connection, signer, fact("p1", kind="customers", happened_at=minutes(-60)))
    values = calculate(connection, hashes, ["nobody"], NOON, 1)
    assert {v.value for v in values} == {None}
    values = calculate(connection, hashes, ["c1"], NOON, 1)
    assert {v.feature: v.value for v in values} == {
        "txn_count_24h": "0",
        "avg_amount_30d": None,
        "countries_7d": "0",
        "new_device": None,
    }


def test_window_edges(connection: Connection, signer: Signer) -> None:
    hashes = register(connection, CONTEXT)
    day = timedelta(days=1)
    add(
        connection,
        signer,
        fact("start", happened_at=NOON - day),
        fact("inside", happened_at=NOON - day + timedelta(microseconds=1)),
        fact("end", happened_at=NOON),
        fact("after", happened_at=NOON + timedelta(microseconds=1)),
    )
    result = recalculate(connection, hashes["txn_count_24h"], "c1", NOON, 4)
    assert (result.value, len(result.fact_ids)) == ("2", 2)


def test_an_old_record_makes_a_new_phone_old(connection: Connection, signer: Signer) -> None:
    new_device = register(connection, CONTEXT)["new_device"]

    def value() -> str | None:
        known = latest_position(connection)
        return recalculate(connection, new_device, "c1", NOON, known).value

    add(connection, signer, device("d1", -30))  # type: ignore[arg-type]
    assert value() == "true"
    add(connection, signer, device("d2", -3 * 1440))  # type: ignore[arg-type]
    assert value() == "false"


def test_a_refresh_covers_new_facts_and_the_previous_owner(
    connection: Connection, signer: Signer
) -> None:
    add(connection, signer, fact("t1"), fact("t2", customer_id="c2"), fact("t3", customer_id="c3"))
    assert {v.customer_id for v in refresh(connection, CONTEXT)} == {"c1", "c2", "c3"}
    assert refresh(connection, CONTEXT) == []
    add(connection, signer, fact("t1", 2, customer_id="c2"))
    assert {v.customer_id for v in refresh(connection, CONTEXT)} == {"c1", "c2"}


def test_a_refresh_replaces_ageing_values(connection: Connection, signer: Signer) -> None:
    add(connection, signer, fact("t1"))
    hashes = register(connection, CONTEXT)
    refresh(connection, CONTEXT)
    impatient = CONTEXT.model_copy(
        update={
            "features": {
                name: feature.model_copy(update={"max_age": timedelta(microseconds=3)})
                for name, feature in CONTEXT.features.items()
            }
        }
    )
    again = refresh(connection, impatient)
    assert len(again) == 4
    assert {v.id for v in newest(connection, "c1", hashes.values()).values()} == {
        v.id for v in again
    }
