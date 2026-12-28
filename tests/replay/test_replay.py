import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

import psycopg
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


def stored(connection: Connection) -> tuple[int, int]:
    """How many replays and reviews there are."""
    row = connection.execute(
        "SELECT (SELECT count(*) FROM replays), (SELECT count(*) FROM reviews)"
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def new_phone(connection: Connection, signer: Signer) -> UUID:
    """The impact run of a late record that would change the decision."""
    late = add(connection, signer, phone("d2", 30, "b")).facts
    return of_facts(connection, [f.position for f in late]).run_id


def lower_average(connection: Connection, signer: Signer) -> UUID:
    """The impact run of a correction that would also change it, for another reason."""
    fixed = add(connection, signer, payment("t1", 60, "20.00", revision=2)).facts
    return of_facts(connection, [f.position for f in fixed]).run_id


def test_replaying_a_run_again_adds_nothing(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, _ = cleared
    run_id = new_phone(connection, signer)
    first = replay_impact(connection, run_id, RulesModel(), signer.verifier)
    assert replay_impact(connection, run_id, Wavering(1), signer.verifier) == first
    assert stored(connection) == (1, 1)


def test_an_inconclusive_replay_can_be_tried_again(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, _ = cleared
    run_id = new_phone(connection, signer)
    results = [
        replay_impact(connection, run_id, model, signer.verifier)[0].result
        for model in (Wavering(1), RulesModel())
    ]
    assert results == ["inconclusive", "changed"]
    assert stored(connection) == (2, 1)


class Failing(RulesModel):
    """Stops answering after a number of calls."""

    def __init__(self, calls: int) -> None:
        self.left = calls

    def assess(self, *args: Any) -> Assessment:
        self.left -= 1
        if self.left < 0:
            raise ConnectionError("the model is down")
        return super().assess(*args)


def test_a_replay_carries_on_after_a_failure(connection: Connection, signer: Signer) -> None:
    load(connection, signer, "before")
    cases = decide_all(connection, signer)
    impact = of_facts(connection, positions_of(connection, load(connection, signer, "after")))
    with pytest.raises(ConnectionError):
        replay_impact(connection, impact.run_id, Failing(10), signer.verifier)
    assert stored(connection)[0] == 1
    replays = replay_impact(connection, impact.run_id, RulesModel(), signer.verifier)
    assert {r.decision_id for r in replays} == set(impact.decisions) <= set(cases)
    changed = sum(r.result == "changed" for r in replays)
    assert stored(connection) == (len(replays), changed)


class Together(RulesModel):
    """Answers only once every replay has reached the model."""

    def __init__(self, count: int) -> None:
        self.barrier = threading.Barrier(count, timeout=30)
        self.waited: set[int] = set()

    def assess(self, *args: Any) -> Assessment:
        if threading.get_ident() not in self.waited:
            self.waited.add(threading.get_ident())
            self.barrier.wait()
        return super().assess(*args)


def at_once(url: str, signer: Signer, runs: Iterable[UUID]) -> None:
    runs = list(runs)
    model = Together(len(runs))

    def one(run_id: UUID) -> None:
        with psycopg.connect(url, autocommit=True) as connection:
            replay_impact(connection, run_id, model, signer.verifier)

    with ThreadPoolExecutor(len(runs)) as pool:
        list(pool.map(one, runs))


def test_two_workers_on_the_same_run(
    cleared: tuple[Connection, UUID], fresh_url: str, signer: Signer
) -> None:
    connection, _ = cleared
    run_id = new_phone(connection, signer)
    at_once(fresh_url, signer, [run_id, run_id])
    assert stored(connection) == (1, 1)


def test_two_corrections_open_one_review(
    cleared: tuple[Connection, UUID], fresh_url: str, signer: Signer
) -> None:
    connection, _ = cleared
    at_once(fresh_url, signer, [new_phone(connection, signer), lower_average(connection, signer)])
    assert stored(connection) == (2, 1)


def test_an_open_review_shows_the_latest_replay(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, _ = cleared
    replay_impact(connection, new_phone(connection, signer), RulesModel(), signer.verifier)
    (first,) = open_reviews(connection)
    # Far below the payment, so the new phone now calls for a block.
    late = add(connection, signer, payment("t1", 60, "20.00", revision=2)).facts
    positions = [*range(1, late[0].position + 1)]
    run_id = of_facts(connection, positions).run_id
    replay_impact(connection, run_id, RulesModel(), signer.verifier)
    (latest,) = open_reviews(connection)
    assert (latest.id, first.detail) == (first.id, "cleared becomes escalated")
    assert latest.detail == "cleared becomes blocked"


def test_a_question_after_an_answer_opens_a_new_review(
    cleared: tuple[Connection, UUID], signer: Signer
) -> None:
    connection, _ = cleared
    replay_impact(connection, new_phone(connection, signer), RulesModel(), signer.verifier)
    (first,) = open_reviews(connection)
    resolve(connection, signer, first.id, "accepted", by="asha", reason="a known phone")
    replay_impact(connection, lower_average(connection, signer), RulesModel(), signer.verifier)
    (second,) = open_reviews(connection)
    assert second.id != first.id


def test_unknown_ids(connection: Connection, signer: Signer) -> None:
    with pytest.raises(NoSuchRun):
        replay_impact(connection, uuid4(), RulesModel(), signer.verifier)
    with pytest.raises(NoSuchReview):
        resolve(connection, signer, uuid4(), "accepted", by="asha", reason="fine")
