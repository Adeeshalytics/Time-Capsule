import time
from datetime import timedelta

import pytest

from capsule.database import Connection
from capsule.features import refresh, register
from capsule.impact import Cause, UnknownChange, of_facts, of_formula, positions_of
from capsule.signing import Signer
from tests.explain.test_explain import (
    ask,
    conclude,
    decide,
    payment,
    payment_now,
    phone,
    store_time,
)
from tests.features.helpers import CONTEXT
from tests.history.helpers import add, fact
from tests.impact.helpers import ALERTS, PLANTED, decide_alert, decide_all, load

pytestmark = pytest.mark.database


def test_late_data_matches_the_answer_key_exactly(connection: Connection, signer: Signer) -> None:
    load(connection, signer, "before")
    decide_all(connection, signer)
    late = load(connection, signer, "after")
    impact = of_facts(connection, positions_of(connection, late))
    assert {(e.case_id, e.feature) for e in impact.effects} == PLANTED
    assert {e.cause for e in impact.effects} == {Cause.LATE_DATA}
    # The ten cases that nothing arrived for were never touched.
    assert impact.considered == len(ALERTS) - 10


def test_a_slow_pipeline_is_told_apart(connection: Connection, signer: Signer) -> None:
    load(connection, signer, "before")
    refresh(connection, CONTEXT)
    late = load(connection, signer, "after")
    # Decisions made after the data arrived, but before anything was recalculated.
    for alert in ALERTS[:30]:
        decide_alert(connection, signer, alert)
    impact = of_facts(connection, positions_of(connection, late))
    cases = {alert.case_id for alert in ALERTS[:30]}
    assert {(e.case_id, e.feature) for e in impact.effects} == {p for p in PLANTED if p[0] in cases}
    assert {e.cause for e in impact.effects} == {Cause.SLOW_PIPELINE}


@pytest.fixture
def ready(connection: Connection, signer: Signer) -> Connection:
    add(connection, signer, payment("t1", 60), payment("t2", 50, "700.00"), phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    return connection


def test_an_old_sighting_outside_the_window(ready: Connection, signer: Signer) -> None:
    """Seen three days ago, so the phone that looked new was not."""
    add(ready, signer, phone("d2", 30, "b"))
    refresh(ready, CONTEXT)
    decide(ready, signer)
    late = add(ready, signer, phone("d3", 3 * 1440, "b")).facts
    (effect,) = of_facts(ready, [f.position for f in late]).effects
    assert (effect.feature, effect.before, effect.after) == ("new_device", "true", "false")


def test_a_fact_between_calculating_and_serving(ready: Connection, signer: Signer) -> None:
    """Learned before the value was served, so comparing with the serving time would miss it."""
    late = add(ready, signer, phone("d2", 30, "b")).facts
    decide(ready, signer)
    (effect,) = of_facts(ready, [f.position for f in late]).effects
    assert (effect.served, effect.after, effect.cause) == ("false", "true", Cause.SLOW_PIPELINE)


def test_facts_already_used_have_no_impact(ready: Connection, signer: Signer) -> None:
    late = add(ready, signer, phone("d2", 30, "b")).facts
    refresh(ready, CONTEXT)
    decide(ready, signer)
    impact = of_facts(ready, [f.position for f in late])
    assert (impact.considered, impact.effects) == (1, [])


def test_a_customer_the_store_did_not_know(connection: Connection, signer: Signer) -> None:
    """The receipt has no value at all here, only the names of what was missing."""
    decide(connection, signer)
    late = add(connection, signer, payment("t1", 60)).facts
    effects = of_facts(connection, [f.position for f in late]).effects
    assert {(e.feature, e.before, e.after) for e in effects} == {
        ("avg_amount_30d", None, "500.00"),
        ("countries_7d", None, "1"),
        ("txn_count_24h", None, "1"),
    }


def test_any_first_record_turns_an_unknown_count_into_zero(
    connection: Connection, signer: Signer
) -> None:
    decide(connection, signer)
    late = add(connection, signer, phone("d1", 60, "a")).facts
    effects = of_facts(connection, [f.position for f in late]).effects
    assert {(e.feature, e.before, e.after) for e in effects} == {
        ("countries_7d", None, "0"),
        ("new_device", None, "true"),
        ("txn_count_24h", None, "0"),
    }


def test_late_data_during_a_wait_for_approval(ready: Connection, signer: Signer) -> None:
    """The agent had already been answered, so a person approving later changes nothing."""
    receipt_id = ask(ready, signer)
    late = add(ready, signer, phone("d2", 30, "b")).facts
    conclude(ready, signer, receipt_id)
    (effect,) = of_facts(ready, [f.position for f in late]).effects
    assert (effect.feature, effect.cause) == ("new_device", Cause.LATE_DATA)


def test_what_happens_during_a_wait_for_approval(ready: Connection, signer: Signer) -> None:
    receipt_id = ask(ready, signer)
    later = add(ready, signer, payment_now(ready, "t3")).facts
    conclude(ready, signer, receipt_id)
    assert of_facts(ready, [f.position for f in later]).effects == []


def test_changes_that_cancel_out(ready: Connection, signer: Signer) -> None:
    decide(ready, signer)
    first = add(ready, signer, payment("t8", 40)).facts
    add(ready, signer, payment("x1", 5, customer_id="c2"))
    second = add(ready, signer, payment("t8", 40, revision=2, withdrawn=True)).facts
    impact = of_facts(ready, [f.position for f in first + second])
    assert (impact.considered, impact.effects) == (1, [])


def test_a_correction_is_compared_with_the_revision_before_it(
    ready: Connection, signer: Signer
) -> None:
    decide(ready, signer)
    fixed = add(ready, signer, payment("t2", 50, "900.00", revision=2)).facts
    (effect,) = of_facts(ready, [f.position for f in fixed]).effects
    assert (effect.feature, effect.before, effect.after) == ("avg_amount_30d", "600.00", "700.00")


def test_a_record_dated_after_the_value_was_calculated(ready: Connection, signer: Signer) -> None:
    """The store held it all along, but its time only came before the value was served."""
    due = store_time(ready) + timedelta(seconds=2)
    value = {"amount_lkr": "600.00", "country": "LK"}
    early = add(ready, signer, fact("t3", happened_at=due, value=value)).facts
    refresh(ready, CONTEXT)
    assert store_time(ready) < due, "calculating took too long for this test to mean anything"
    while store_time(ready) <= due:
        time.sleep(0.1)
    decide(ready, signer)
    (effect,) = of_facts(ready, [f.position for f in early]).effects
    assert (effect.feature, effect.served) == ("txn_count_24h", "2")
    assert (effect.before, effect.after, effect.cause) == ("2", "3", Cause.SLOW_PIPELINE)


def test_someone_elses_facts_in_between_are_left_out(ready: Connection, signer: Signer) -> None:
    decide(ready, signer)
    mine = add(ready, signer, payment("t8", 40, "9.00")).facts
    add(ready, signer, phone("d2", 30, "b"))
    mine += add(ready, signer, payment("t9", 40, "9.00")).facts
    effects = {e.feature: e for e in of_facts(ready, [f.position for f in mine]).effects}
    assert effects.keys() == {"avg_amount_30d", "txn_count_24h"}
    assert (effects["txn_count_24h"].before, effects["txn_count_24h"].after) == ("2", "4")


def test_a_corrected_formula(ready: Connection, signer: Signer) -> None:
    decide(ready, signer)
    count = CONTEXT.features["txn_count_24h"]
    shorter = count.model_copy(update={"window": timedelta(minutes=55), "version": 2})
    fixed = CONTEXT.model_copy(update={"features": CONTEXT.features | {"txn_count_24h": shorter}})
    wrong, right = (register(ready, c)["txn_count_24h"] for c in (CONTEXT, fixed))
    (effect,) = of_formula(ready, wrong, right).effects
    assert (effect.before, effect.after, effect.cause) == ("2", "1", Cause.WRONG_FORMULA)


def test_an_unknown_change(connection: Connection) -> None:
    with pytest.raises(UnknownChange):
        positions_of(connection, "no-such-batch")
