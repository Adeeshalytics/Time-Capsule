from uuid import uuid4

import pytest

from capsule.database import Connection
from capsule.explain import NoSuchDecision, explain, timeline
from capsule.signing import Signer
from tests.explain.test_explain import (  # noqa: F401
    ask,
    conclude,
    decide,
    payment,
    payment_now,
    phone,
    ready,
)
from tests.history.helpers import add

pytestmark = pytest.mark.database


def test_each_arrival_and_the_decision_is_a_moment(
    ready: Connection,  # noqa: F811
    signer: Signer,
) -> None:
    decision_id = decide(ready, signer)
    late = add(ready, signer, phone("d2", 30, "b"), batch="late").facts[0]
    (fixed,) = add(
        ready, signer, payment("t2", 50, revision=2, withdrawn=True), batch="fixed"
    ).facts
    add(ready, signer, payment("x1", 5, customer_id="c2"))
    moments = timeline(ready, decision_id)
    assert [m.at for m in moments] == sorted(m.at for m in moments)
    at = [m.decision for m in moments].index(True)
    assert at >= 1 and moments[at].facts == []
    after = moments[at + 1 :]
    assert [[f.fact_id for f in m.facts] for m in after] == [[late.fact_id], [fixed.fact_id]]
    assert [m.values["new_device"] for m in moments[at:]] == ["false", "true", "true"]
    assert [m.values["txn_count_24h"] for m in moments[at:]] == ["2", "2", "1"]

    features = explain(ready, decision_id, signer.verifier).features
    assert moments[at].values == {f.name: f.known for f in features}
    assert moments[-1].values == {f.name: f.true for f in features}


def test_a_record_moved_to_another_customer_is_still_seen(
    ready: Connection,  # noqa: F811
    signer: Signer,
) -> None:
    decision_id = decide(ready, signer)
    add(ready, signer, payment("t2", 50, revision=2, customer_id="c2"))
    assert [m.values["txn_count_24h"] for m in timeline(ready, decision_id)][-2:] == ["2", "1"]


def test_an_unknown_decision(connection: Connection) -> None:
    with pytest.raises(NoSuchDecision):
        timeline(connection, uuid4())


def test_the_agent_answers_before_a_person_approves(
    ready: Connection,  # noqa: F811
    signer: Signer,
) -> None:
    receipt_id = ask(ready, signer)
    add(ready, signer, phone("d2", 30, "b"), payment_now(ready, "t3"), batch="late")
    moments = timeline(ready, conclude(ready, signer, receipt_id))
    assert [m.decision for m in moments[-2:]] == [True, False]
    assert [m.values["new_device"] for m in moments[-2:]] == ["false", "true"]
    assert [m.values["txn_count_24h"] for m in moments[-2:]] == ["2", "2"]
