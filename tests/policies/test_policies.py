from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from capsule.agents.fraud import POLICY_QUESTION
from capsule.agents.model import Alert, Assessment, Features, Passages, RulesModel
from capsule.database import Connection
from capsule.explain import explain
from capsule.features import refresh
from capsule.impact import Cause, of_policy
from capsule.policies import (
    ChangedVersion,
    Passage,
    PolicyFile,
    WordHashes,
    add_version,
    apply_access,
    read_policy,
    search,
    set_access,
)
from capsule.replay import replay_impact
from capsule.signing import Signer
from capsule.verify import verify_ledger
from tests.explain.test_explain import payment, phone
from tests.features.helpers import CONTEXT
from tests.history.helpers import add
from tests.impact.helpers import ALERTS, decide_alert

pytestmark = pytest.mark.database

WORDS = WordHashes()
POLICIES = [read_policy(path) for path in sorted(Path("policies").glob("*.md"))]


def now(connection: Connection) -> datetime:
    row = connection.execute("SELECT store_now()").fetchone()
    assert row is not None
    moment: datetime = row[0]
    return moment


def policy(version: int, days_ago: int, content: str, document: str = "fraud-policy") -> PolicyFile:
    applies = datetime.now(UTC) - timedelta(days=days_ago)
    return PolicyFile(document, version, applies, None, content)


def find(
    connection: Connection,
    query: str,
    caller: str = "fraud-agent",
    documents: Sequence[str] = ("fraud-policy", "staff-policy"),
    **times: datetime,
) -> list[Passage]:
    moment = now(connection)
    return search(
        connection,
        query,
        caller=caller,
        documents=documents,
        at=times.get("at", moment),
        known_at=times.get("known_at", moment),
        embedder=WORDS,
        limit=5,
    )


@pytest.fixture
def library(connection: Connection) -> Connection:
    for file in POLICIES:
        assert add_version(connection, file, WORDS)
        assert not add_version(connection, file, WORDS)
    apply_access(connection, CONTEXT)
    return connection


@pytest.mark.parametrize(
    ("query", "section"),
    [
        ("customer pays from a phone never seen before", "New phones"),
        ("card used in several countries", "Countries"),
        ("too many payments in one day", "Payment frequency"),
        ("payment far above the average amount", "Unusual amounts"),
        ("what if a fact is missing", "Missing information"),
        ("a bank record was corrected later", "Corrected records"),
    ],
)
def test_the_right_section_comes_first(library: Connection, query: str, section: str) -> None:
    assert find(library, query)[0].section == section


def test_the_agents_question_finds_every_rule_it_uses(library: Connection) -> None:
    sections = {p.section for p in find(library, POLICY_QUESTION)}
    assert sections == {
        "New phones",
        "Countries",
        "Payment frequency",
        "Unusual amounts",
        "Missing information",
    }


def test_each_moment_has_its_own_policy(library: Connection) -> None:
    march, august = datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
    assert {p.version for p in find(library, "new phone", at=march)} == {1}
    assert {p.version for p in find(library, "new phone", at=august)} == {2}
    assert find(library, "new phone", at=datetime(2025, 1, 1, tzinfo=UTC)) == []


def test_a_version_stored_late_was_not_known_before(connection: Connection) -> None:
    add_version(connection, policy(1, 30, "## Phones\n\nold rule"), WORDS)
    set_access(connection, "fraud-agent", "fraud-policy", allowed=True)
    before = now(connection)
    add_version(connection, policy(2, 20, "## Phones\n\nnew rule"), WORDS)
    assert [p.content for p in find(connection, "phones", known_at=before)] == ["old rule"]
    assert [p.content for p in find(connection, "phones")] == ["new rule"]


def test_a_policy_can_end(connection: Connection) -> None:
    applies = datetime.now(UTC) - timedelta(days=9)
    ended = PolicyFile("fraud-policy", 1, applies, applies + timedelta(days=5), "## A\n\nphones")
    add_version(connection, ended, WORDS)
    set_access(connection, "fraud-agent", "fraud-policy", allowed=True)
    assert find(connection, "phones") == []
    assert len(find(connection, "phones", at=applies + timedelta(days=1))) == 1


def test_access_is_checked_inside_the_search(library: Connection) -> None:
    secret = "\n\n".join(f"## New phone {n}\n\nnew phone new phone" for n in range(30))
    add_version(library, policy(1, 9, secret, "staff-policy"), WORDS)
    found = find(library, "new phone")
    # Thirty better matches it may not see must not push out what it may.
    assert len(found) == 5
    assert {p.document for p in found} == {"fraud-policy"}
    assert find(library, "new phone", caller="stranger") == []
    set_access(library, "fraud-agent", "staff-policy", allowed=True)
    assert find(library, "new phone")[0].document == "staff-policy"


def test_removed_access_counts_from_the_next_search(library: Connection) -> None:
    then = now(library)
    assert find(library, "new phone")
    assert set_access(library, "fraud-agent", "fraud-policy", allowed=False)
    assert find(library, "new phone") == []
    assert find(library, "new phone", at=then, known_at=then) == [], "not even for the past"


@pytest.mark.parametrize(
    "query", ["", "the of and", "'); DROP TABLE passages; --", "a & | ! b", "…"]
)
def test_odd_questions_do_no_harm(library: Connection, query: str) -> None:
    assert len(find(library, query)) <= 5


def test_a_stored_version_cannot_be_replaced(library: Connection) -> None:
    changed = PolicyFile("fraud-policy", 1, POLICIES[0].applies_from, None, "## New\n\nrule")
    with pytest.raises(ChangedVersion):
        add_version(library, changed, WORDS)


@pytest.fixture
def decided(connection: Connection, signer: Signer) -> tuple[Connection, Any]:
    """A decision made while only the first policy was stored."""
    add_version(connection, POLICIES[0], WORDS)
    apply_access(connection, CONTEXT)
    add(connection, signer, payment("t1", 60), phone("d1", 9000, "a"), phone("d2", 30, "b"))
    refresh(connection, CONTEXT)
    alert = ALERTS[0].model_copy(update={"customer_id": "c1", "amount_lkr": "500.00"})
    return connection, decide_alert(connection, signer, alert)


def test_an_old_decision_shows_the_old_policy(
    decided: tuple[Connection, Any], signer: Signer
) -> None:
    connection, decision_id = decided
    add_version(connection, POLICIES[1], WORDS)
    explanation = explain(connection, decision_id, signer.verifier)
    assert {(p.document, p.version) for p in explanation.passages} == {("fraud-policy", 1)}
    assert [p.section for p in explanation.passages if p.cited] == ["New phones"]
    assert verify_ledger(connection, signer.verifier) == []


def test_a_policy_stored_late_reaches_past_decisions(
    decided: tuple[Connection, Any], signer: Signer
) -> None:
    connection, decision_id = decided
    assert of_policy(connection, "fraud-policy").effects == []
    add_version(connection, POLICIES[1], WORDS)
    impact = of_policy(connection, "fraud-policy")
    (effect,) = impact.effects
    assert (effect.decision_id, effect.before, effect.after) == (decision_id, "1", "2")
    assert effect.cause is Cause.POLICY_CHANGE
    (replay,) = replay_impact(connection, impact.run_id, RulesModel(), signer.verifier)
    assert replay.result == "same"


class Reader(RulesModel):
    """Remembers which policy versions it was shown."""

    def __init__(self) -> None:
        self.seen: list[set[tuple[str, int]]] = []

    def assess(self, alert: Alert, features: Features, passages: Passages = ()) -> Assessment:
        self.seen.append({(p["document"], p["version"]) for p in passages})
        return super().assess(alert, features, passages)


def undocumented(connection: Connection, signer: Signer) -> Any:
    """A decision made before any policy was stored."""
    add(connection, signer, payment("t1", 60), phone("d1", 9000, "a"), phone("d2", 30, "b"))
    refresh(connection, CONTEXT)
    alert = ALERTS[0].model_copy(update={"customer_id": "c1", "amount_lkr": "500.00"})
    return decide_alert(connection, signer, alert)


def test_a_first_policy_stored_late(connection: Connection, signer: Signer) -> None:
    apply_access(connection, CONTEXT)
    decision_id = undocumented(connection, signer)
    add_version(connection, POLICIES[0], WORDS)
    impact = of_policy(connection, "fraud-policy")
    (effect,) = impact.effects
    assert (effect.decision_id, effect.served) == (decision_id, None)
    assert (effect.before, effect.after) == (None, "1")
    reader = Reader()
    replay_impact(connection, impact.run_id, reader, signer.verifier)
    assert reader.seen == [set()] * 3 + [{("fraud-policy", 1)}] * 3


def test_a_policy_the_agent_may_not_read(connection: Connection, signer: Signer) -> None:
    undocumented(connection, signer)
    add_version(connection, POLICIES[0], WORDS)
    impact = of_policy(connection, "fraud-policy")
    assert (impact.considered, impact.effects) == (0, [])


def test_a_policy_nobody_searched(connection: Connection, signer: Signer) -> None:
    set_access(connection, "fraud-agent", "staff-policy", allowed=True)
    undocumented(connection, signer)
    add_version(connection, policy(1, 30, "## Staff\n\nnew phone", "staff-policy"), WORDS)
    assert of_policy(connection, "staff-policy").considered == 0


def test_a_version_that_had_already_expired(
    decided: tuple[Connection, Any],
) -> None:
    """A search never falls back to an older version, so none applied."""
    connection, _ = decided
    begins, ends = (datetime.now(UTC) - timedelta(days=count) for count in (3, 1))
    expired = PolicyFile("fraud-policy", 9, begins, ends, "## New phones\n\nrule")
    add_version(connection, expired, WORDS)
    (effect,) = of_policy(connection, "fraud-policy").effects
    assert (effect.before, effect.after) == ("1", None)


def test_changed_policy_text_is_found(decided: tuple[Connection, Any], signer: Signer) -> None:
    connection, _ = decided
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute("UPDATE passages SET content = 'anything goes'")
    problems = verify_ledger(connection, signer.verifier)
    assert any("policy section" in problem for problem in problems)
