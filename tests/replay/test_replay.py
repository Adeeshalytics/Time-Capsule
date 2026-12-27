from typing import Any
from uuid import UUID, uuid4

import pytest

from capsule.agents.model import Assessment, RulesModel, guarded
from capsule.database import Connection
from capsule.features import refresh
from capsule.impact import of_facts, positions_of
from capsule.receipts.serve import typed
from capsule.replay import (
    AlreadyResolved,
    NoSuchReview,
    NoSuchRun,
    open_reviews,
    replay_decision,
    replay_impact,
    resolve,
)
from capsule.signing import Signer
from capsule.verify import verify_ledger
from tests.explain.test_explain import payment, phone
from tests.features.helpers import CONTEXT, expected_values
from tests.history.helpers import add
from tests.impact.helpers import ALERTS, CHANGES, decide_alert, decide_all, load

pytestmark = pytest.mark.database


def outcomes(*phases: str) -> dict[str, str]:
    """What the agent should decide, from values worked out without the store."""
    values = expected_values(*phases)
    found: dict[str, str] = {}
    for alert in ALERTS:
        features = {
            name: typed(value, CONTEXT.features[name].value_type)
            for name, value in values[alert.customer_id].items()
        }
        found[alert.case_id] = guarded(RulesModel(), alert, features).outcome
    return found


def test_planted_corrections_change_the_right_decisions(
    connection: Connection, signer: Signer
) -> None:
    load(connection, signer, "before")
    cases = decide_all(connection, signer)
    late = load(connection, signer, "after")
    impact = of_facts(connection, positions_of(connection, late))
    replays = replay_impact(connection, impact.run_id, RulesModel(), signer.verifier)
    first, corrected = outcomes("before"), outcomes("before", "after")
    changed = {cases[r.decision_id] for r in replays if r.result == "changed"}
    assert changed == {case for case in first if first[case] != corrected[case]}
    assert {r.result for r in replays} == {"same", "changed"}
    harmless = {"CORRECTED_MERCHANT", "LATE_BUT_TOO_OLD"}
    assert not changed & {c["caseId"] for c in CHANGES if c["plant"] in harmless}
    phones = {c["caseId"] for c in CHANGES if c["plant"].endswith("_PHONE")}
    assert phones <= changed
    for result in replays:
        case = cases[result.decision_id]
        assert (result.control, result.corrected) == ([first[case]] * 3, [corrected[case]] * 3)
    assert {review.case_id for review in open_reviews(connection)} == changed


@pytest.fixture
def cleared(connection: Connection, signer: Signer) -> tuple[Connection, UUID]:
    """One cleared alert, whose correction would escalate it."""
    alert = ALERTS[0].model_copy(update={"customer_id": "c1", "amount_lkr": "500.00"})
    add(connection, signer, payment("t1", 60), phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    return connection, decide_alert(connection, signer, alert)


NEW_PHONE = {"new_device": "true"}


def test_a_replay_writes_nothing(cleared: tuple[Connection, UUID], signer: Signer) -> None:
    connection, decision_id = cleared
    count = "SELECT (SELECT count(*) FROM ledger), (SELECT count(*) FROM decisions)"
    before = connection.execute(count).fetchone()
    result = replay_decision(connection, decision_id, NEW_PHONE, RulesModel(), signer.verifier)
    assert (result.result, result.detail) == ("changed", "cleared becomes escalated")
    assert connection.execute(count).fetchone() == before


class Wavering(RulesModel):
    """Changes its mind on chosen runs."""

    def __init__(self, *wrong: int) -> None:
        self.calls, self.wrong = 0, wrong

    def assess(self, *args: Any) -> Assessment:
        self.calls += 1
        if self.calls in self.wrong:
            return Assessment(risk="high", outcome="blocked", reason="a whim")
        return super().assess(*args)


@pytest.mark.parametrize("wrong", [(1,), (2,), (3,), (1, 2, 3)])
def test_an_unreliable_control_is_inconclusive(
    cleared: tuple[Connection, UUID], signer: Signer, wrong: tuple[int, ...]
) -> None:
    connection, decision_id = cleared
    model = Wavering(*wrong)
    result = replay_decision(connection, decision_id, NEW_PHONE, model, signer.verifier)
    assert (result.result, result.corrected) == ("inconclusive", [])
    assert model.calls == 3, "it must stop after the control"


def test_an_unreliable_corrected_run_is_inconclusive(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, decision_id = cleared
    result = replay_decision(connection, decision_id, NEW_PHONE, Wavering(5), signer.verifier)
    assert result.result == "inconclusive"


def test_a_different_model_or_prompt_is_inconclusive(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, decision_id = cleared
    for name in ("name", "prompt_hash"):
        model = RulesModel()
        setattr(model, name, "other")
        result = replay_decision(connection, decision_id, NEW_PHONE, model, signer.verifier)
        assert (result.result, result.control) == ("inconclusive", [])


def test_an_edited_receipt_is_not_replayed(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, decision_id = cleared
    connection.execute("ALTER TABLE ledger DISABLE TRIGGER USER")
    connection.execute(
        "UPDATE ledger SET body = jsonb_set(body, '{step}', '\"x\"') WHERE kind = 'receipt'"
    )
    result = replay_decision(connection, decision_id, NEW_PHONE, RulesModel(), signer.verifier)
    assert "changed after it was signed" in result.detail


def test_reviews_are_resolved_once_and_signed(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, decision_id = cleared
    late = add(connection, signer, phone("d2", 30, "b")).facts
    impact = of_facts(connection, [f.position for f in late])
    replay_impact(connection, impact.run_id, RulesModel(), signer.verifier)
    (review,) = open_reviews(connection)
    assert review.decision_id == decision_id
    with pytest.raises(ValueError, match="name and a reason"):
        resolve(connection, signer, review.id, "reopened", by="asha", reason=" ")
    resolve(connection, signer, review.id, "reopened", by="asha", reason="a new phone")
    assert open_reviews(connection) == []
    with pytest.raises(AlreadyResolved):
        resolve(connection, signer, review.id, "accepted", by="ravi", reason="fine")
    assert verify_ledger(connection, signer.verifier) == []
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute("UPDATE review_outcomes SET resolution = 'accepted'")
    assert verify_ledger(connection, signer.verifier) != []


def test_unknown_ids(connection: Connection, signer: Signer) -> None:
    with pytest.raises(NoSuchRun):
        replay_impact(connection, uuid4(), RulesModel(), signer.verifier)
    with pytest.raises(NoSuchReview):
        resolve(connection, signer, uuid4(), "accepted", by="asha", reason="fine")
