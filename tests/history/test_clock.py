"""The server clock can jump back. Nothing already stored may then look as if it comes later."""

from datetime import timedelta
from pathlib import Path

import psycopg
import pytest

from capsule.agents.model import RulesModel
from capsule.database import Connection
from capsule.explain import explain
from capsule.features import refresh
from capsule.impact import of_facts, positions_of
from capsule.policies import WordHashes, add_version, apply_access, read_policy
from capsule.replay import replay_impact
from capsule.signing import Signer
from tests.explain.test_explain import payment, phone
from tests.features.helpers import CONTEXT
from tests.history.helpers import add
from tests.impact.helpers import ALERTS, decide_alert

pytestmark = pytest.mark.database

POLICY = read_policy(Path("policies/fraud-policy-2.md"))
ALERT = ALERTS[0].model_copy(update={"customer_id": "c1", "amount_lkr": "500.00"})


@pytest.fixture
def ahead(connection: Connection) -> Connection:
    """A store whose latest answer was given an hour ahead of what the clock says now."""
    connection.execute(
        "UPDATE history_watermark SET asked_at = clock_timestamp() + interval '1 hour'"
    )
    return connection


def test_a_refresh_uses_every_stored_fact(ahead: Connection, signer: Signer) -> None:
    add(ahead, signer, payment("t1", 60), phone("d1", 9000, "a"), phone("d2", 30, "b"))
    values = refresh(ahead, CONTEXT)
    assert {value.known_up_to for value in values} == {3}
    assert all(value.calculated_at >= value.happened_before for value in values)


def test_a_decision_follows_what_it_was_based_on(ahead: Connection, signer: Signer) -> None:
    add(ahead, signer, payment("t1", 60), phone("d1", 9000, "a"), phone("d2", 30, "b"))
    refresh(ahead, CONTEXT)
    add_version(ahead, POLICY, WordHashes())
    apply_access(ahead, CONTEXT)
    found = explain(ahead, decide_alert(ahead, signer, ALERT), signer.verifier)
    learned = ahead.execute("SELECT max(learned_at) FROM facts").fetchone()
    assert learned is not None
    assert found.decided_at > learned[0]
    assert found.known_up_to == 3
    assert found.passages, "the policy was stored before the decision"


def test_a_fact_stored_after_a_decision_was_not_known_then(
    connection: Connection, signer: Signer
) -> None:
    connection.execute("SELECT tick()")
    connection.execute("UPDATE store_clock SET at = at + interval '1 hour'")
    add(connection, signer, payment("t1", 60), phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    decision_id = decide_alert(connection, signer, ALERT)
    late = add(connection, signer, phone("d2", 30, "b")).facts[0]
    found = explain(connection, decision_id, signer.verifier)
    assert late.learned_at > found.decided_at
    assert (found.known_up_to, found.true_up_to) == (2, 3)
    impact = of_facts(connection, positions_of(connection, str(late.fact_id)))
    assert [effect.decision_id for effect in impact.effects] == [decision_id]
    (replay,) = replay_impact(connection, impact.run_id, RulesModel(), signer.verifier)
    assert replay.result == "changed"


def test_the_store_clock_only_moves_forward(connection: Connection) -> None:
    connection.execute("SELECT tick()")
    connection.execute("UPDATE store_clock SET at = at + interval '1 hour'")
    times = [connection.execute(f"SELECT {name}()".encode()).fetchone() for name in ORDER]
    moments = [row[0] for row in times if row]
    assert moments == sorted(moments) and len(moments) == len(ORDER)
    assert moments[-1] - moments[0] < timedelta(seconds=1)
    with pytest.raises(psycopg.errors.InvalidParameterValue, match="future"):
        connection.execute("SELECT position_at(store_now() + interval '1 minute')")


ORDER = ("store_now", "tick", "tick", "store_now")
