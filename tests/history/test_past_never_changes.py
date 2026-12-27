"""Random histories, compared with a simple model and with every view taken earlier."""

import os
from dataclasses import dataclass

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from capsule.database import Connection
from capsule.history import NewFact, facts_as_of, latest_position, verify_facts
from capsule.signing import Signer
from tests.history.helpers import add, fact, minutes

pytestmark = pytest.mark.database

HISTORIES = int(os.environ.get("CAPSULE_HISTORIES", "25"))
SHARDS = 8
CUSTOMERS = ["c1", "c2"]
TIMES = [0, 10, 20, 30]


@dataclass(frozen=True)
class Version:
    key: str
    revision: int
    customer: str
    minute: int
    amount: int
    withdrawn: bool

    def as_fact(self) -> NewFact:
        return fact(
            self.key,
            self.revision,
            customer_id=self.customer,
            happened_at=minutes(self.minute),
            value={"amount": self.amount},
            withdrawn=self.withdrawn,
        )


versions = st.builds(
    Version,
    key=st.sampled_from(["a", "b", "c"]),
    revision=st.integers(1, 4),
    customer=st.sampled_from(CUSTOMERS),
    minute=st.sampled_from(TIMES),
    amount=st.integers(0, 9),
    withdrawn=st.booleans(),
)
histories = st.lists(versions, min_size=1, max_size=12, unique_by=lambda v: (v.key, v.revision))
type View = list[tuple[str, int, int]]


def expected(known: list[Version], minute: int, customer: str | None) -> View:
    winners: dict[str, Version] = {}
    for version in known:
        if version.key not in winners or winners[version.key].revision < version.revision:
            winners[version.key] = version
    return sorted(
        (v.key, v.revision, v.amount)
        for v in winners.values()
        if not v.withdrawn and v.minute <= minute and customer in (None, v.customer)
    )


def view(connection: Connection, position: int, minute: int, customer: str | None) -> View:
    found = facts_as_of(connection, minutes(minute), position, customer)
    return sorted((f.source_key, f.revision, f.value["amount"]) for f in found)


@pytest.mark.parametrize("shard", range(SHARDS))
def test_the_past_never_changes(shard: int, fresh_url: str, signer: Signer) -> None:
    questions = [(minute, customer) for minute in TIMES for customer in (None, *CUSTOMERS)]

    with psycopg.connect(fresh_url) as connection:

        @settings(
            max_examples=HISTORIES,
            deadline=None,
            database=None,
            suppress_health_check=[HealthCheck.too_slow],
        )
        @given(history=histories)
        def check(history: list[Version]) -> None:
            connection.execute("SELECT 1")  # one transaction per history, undone at the end
            try:
                for count, version in enumerate(history, start=1):
                    add(connection, signer, version.as_fact())
                    assert latest_position(connection) == count
                    for minute, customer in questions[count % 3 :: 3]:
                        assert view(connection, count, minute, customer) == expected(
                            history[:count], minute, customer
                        )
                for position in range(len(history) + 1):
                    for minute, customer in questions[position % 3 :: 3]:
                        assert view(connection, position, minute, customer) == expected(
                            history[:position], minute, customer
                        )
                assert verify_facts(connection, signer.verifier) == []
            finally:
                connection.rollback()

        check()
