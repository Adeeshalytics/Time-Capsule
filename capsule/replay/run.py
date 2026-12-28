"""Running a past decision again, first as it was and then with corrected facts."""

import hashlib
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import version
from typing import Any, Literal
from uuid import UUID

from langgraph.checkpoint.memory import InMemorySaver
from psycopg.rows import class_row

from capsule.agents.fraud import NAME, VERSION, build
from capsule.agents.model import Alert, Model
from capsule.database import Connection
from capsule.definitions.models import Feature
from capsule.impact.find import POLICY
from capsule.notices.queue import announce
from capsule.policies import Embedder, WordHashes, search
from capsule.receipts.ledger import is_genuine
from capsule.receipts.serve import typed
from capsule.signing import Verifier

type Result = Literal["same", "changed", "inconclusive"]
type Values = dict[str, int | str | bool | None]

TIMES = 3


class NoSuchRun(LookupError):
    pass


class CannotReplay(Exception):
    """The original decision cannot be run again under the same conditions."""


@dataclass(frozen=True)
class Replay:
    decision_id: UUID
    result: Result
    detail: str
    original: str
    control: list[str]
    corrected: list[str]


@dataclass
class RecordedClient:
    """Answers from a receipt and keeps the decision to itself, so a replay can write nowhere."""

    features: Values
    passages: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)

    def get_context(
        self,
        *,
        case_id: str,
        step: str,
        customer_id: str,
        features: list[str],
        policy_question: str,
        key: str,
    ) -> dict[str, Any]:
        if missing := sorted(set(features) - self.features.keys()):
            raise CannotReplay(f"the receipts do not hold {', '.join(missing)}")
        return {
            "features": {name: self.features[name] for name in features},
            "passages": self.passages,
            "receipt_id": "recorded",
        }

    def record_decision(self, decision: dict[str, Any], key: str) -> dict[str, Any]:
        self.decisions.append(decision)
        return {"decision_id": "recorded"}


def replay_impact(
    connection: Connection,
    run_id: UUID,
    model: Model,
    verifier: Verifier,
    on_result: Callable[[Replay], None] = lambda _: None,
    embedder: Embedder | None = None,
) -> list[Replay]:
    """Replay every decision an impact run found. Those that change go to a person.

    A decision this run already has a clear answer for is not replayed again, so a job that stopped
    halfway can simply be started once more.
    """
    if not connection.execute("SELECT 1 FROM impact_runs WHERE id = %s", [run_id]).fetchone():
        raise NoSuchRun(str(run_id))
    corrections: dict[UUID, dict[str, str | None]] = {}
    for decision_id, feature, value in connection.execute(
        "SELECT r.decision_id, r.feature, r.after_value FROM impact_results r"
        " JOIN decisions d ON d.id = r.decision_id"
        " WHERE r.run_id = %s ORDER BY d.decided_at, d.id",
        [run_id],
    ).fetchall():
        corrections.setdefault(decision_id, {})[feature] = value
    replays = []
    for decision_id, corrected in corrections.items():
        replay = _answered(connection, run_id, decision_id)
        if replay is None:
            replay = _save(
                connection,
                run_id,
                replay_decision(connection, decision_id, corrected, model, verifier, embedder),
            )
        on_result(replay)
        replays.append(replay)
    return replays


def replay_decision(
    connection: Connection,
    decision_id: UUID,
    corrections: Mapping[str, str | None],
    model: Model,
    verifier: Verifier,
    embedder: Embedder | None = None,
) -> Replay:
    """Compare a decision with and without corrected values. Stores nothing.

    The first runs use the original values. Unless they all repeat the original decision, a
    difference in the later runs would say nothing about the correction.
    """
    row = connection.execute("SELECT body FROM ledger WHERE id = %s", [decision_id]).fetchone()
    assert row is not None
    body = row[0]
    original = body.get("recommended") or body["outcome"]
    control: list[str] = []
    corrected: list[str] = []

    def finish(result: Result, detail: str) -> Replay:
        return Replay(decision_id, result, detail, original, control, corrected)

    try:
        _check_conditions(body, model)
        values, types = _recorded(connection, decision_id, body["receipt_ids"], verifier)
        alert = Alert(**body["inputs"])
        shown = _shown(connection, body["receipt_ids"])
        control += [_run(alert, values, shown, model) for _ in range(TIMES)]
        if set(control) != {original}:
            return finish("inconclusive", f"the original facts gave {_list(control)}")
        fixed = values | {
            name: typed(v, types[name]) for name, v in corrections.items() if name in types
        }
        policies = {name.removeprefix(POLICY) for name in corrections if name.startswith(POLICY)}
        if policies:
            shown = _in_force(connection, body, policies, embedder or WordHashes())
        corrected += [_run(alert, fixed, shown, model) for _ in range(TIMES)]
    except CannotReplay as error:
        return finish("inconclusive", str(error))
    if len(set(corrected)) != 1:
        return finish("inconclusive", f"the corrected facts gave {_list(corrected)}")
    if corrected[0] == original:
        return finish("same", f"still {original}")
    return finish("changed", f"{original} becomes {corrected[0]}")


def _check_conditions(body: Mapping[str, Any], model: Model) -> None:
    now = {
        "agent": NAME,
        "agent_version": VERSION,
        "model": model.name,
        "prompt_hash": model.prompt_hash,
        "code_version": version("time-capsule"),
    }
    for name, value in now.items():
        if body[name] != value:
            raise CannotReplay(f"{name} was {body[name]} and is now {value}")
    if missing := sorted(Alert.model_fields.keys() - body["inputs"].keys()):
        raise CannotReplay(f"the decision was recorded without {', '.join(missing)}")


def _recorded(
    connection: Connection, decision_id: UUID, receipt_ids: Sequence[str], verifier: Verifier
) -> tuple[Values, dict[str, str]]:
    """The values the agent was given, from its receipts, and each feature's type."""
    entries = [decision_id, *map(UUID, receipt_ids)]
    if not all(is_genuine(connection, entry, verifier) for entry in entries):
        raise CannotReplay("a record was changed after it was signed")
    values: Values = {}
    types: dict[str, str] = {}
    rows = connection.execute(
        "SELECT body FROM ledger WHERE id = ANY(%s) ORDER BY number", [entries[1:]]
    )
    for (receipt,) in rows.fetchall():
        for item in receipt["features"]:
            name = item["name"]
            types[name] = _type(connection, item["definition_hash"])
            values[name] = typed(item["value"], types[name])
    return values, types


def _type(connection: Connection, definition_hash: str | None) -> str:
    row = connection.execute(
        "SELECT definition FROM feature_definitions WHERE hash = %s", [definition_hash]
    ).fetchone()
    return Feature.model_validate(row[0]).value_type if row else "decimal"


def _shown(connection: Connection, receipt_ids: Sequence[str]) -> list[dict[str, Any]]:
    """The policy passages on the receipts, in the order the agent saw them."""
    found = []
    for receipt_id in receipt_ids:
        row = connection.execute("SELECT body FROM ledger WHERE id = %s", [receipt_id]).fetchone()
        assert row is not None
        for passage in row[0].get("passages", []):
            content = connection.execute(
                "SELECT content FROM passages WHERE id = %s", [passage["passage_id"]]
            ).fetchone()
            if (
                content is None
                or hashlib.sha256(content[0].encode()).hexdigest() != passage["content_hash"]
            ):
                raise CannotReplay("a policy passage was changed after it was shown")
            found.append(
                {
                    "id": passage["passage_id"],
                    "document": passage["document"],
                    "version": passage["version"],
                    "section": passage["section"],
                    "content": content[0],
                }
            )
    return found


def _in_force(
    connection: Connection, body: Mapping[str, Any], changed: Collection[str], embedder: Embedder
) -> list[dict[str, Any]]:
    """What the same policy question finds for the same moment, knowing what we know now."""
    row = connection.execute(
        "SELECT body FROM ledger WHERE id = ANY(%s) AND body->>'policy_question' IS NOT NULL"
        " ORDER BY number DESC LIMIT 1",
        [[UUID(i) for i in body["receipt_ids"]]],
    ).fetchone()
    clock = connection.execute("SELECT store_now()").fetchone()
    if row is None or clock is None:
        return []
    receipt = row[0]
    # Older receipts do not say how the search was made.
    made = receipt.get("policy_search") or {
        "documents": sorted({p["document"] for p in receipt["passages"]} | set(changed)),
        "limit": max(1, len(receipt["passages"])),
    }
    found = search(
        connection,
        receipt["policy_question"],
        caller=receipt["caller"],
        documents=made["documents"],
        at=datetime.fromisoformat(receipt["served_at"]),
        known_at=clock[0],
        embedder=embedder,
        limit=made["limit"],
    )
    return [
        {
            "id": str(p.id),
            "document": p.document,
            "version": p.version,
            "section": p.section,
            "content": p.content,
        }
        for p in found
    ]


def _run(alert: Alert, values: Values, passages: list[dict[str, Any]], model: Model) -> str:
    """What the agent recommends, using the same graph that made the decision."""
    client = RecordedClient(values, passages)
    graph = build(client, model, InMemorySaver())
    start = {"alert": alert.model_dump(), "run_id": "replay"}
    state = graph.invoke(start, {"configurable": {"thread_id": "replay"}})
    return str(state["recommended"])


def _list(outcomes: Sequence[str]) -> str:
    return ", ".join(outcomes)


def _answered(connection: Connection, run_id: UUID, decision_id: UUID) -> Replay | None:
    with connection.cursor(row_factory=class_row(Replay)) as cursor:
        return cursor.execute(
            "SELECT decision_id, result, detail, original, control, corrected FROM replays"
            " WHERE impact_run_id = %s AND decision_id = %s AND result <> 'inconclusive'"
            " ORDER BY created_at LIMIT 1",
            [run_id, decision_id],
        ).fetchone()


def _save(connection: Connection, run_id: UUID, replay: Replay) -> Replay:
    """Store a replay, unless another worker answered first, and return the one that counts."""
    with connection.transaction():
        # The chain's lock, which resolving a review also takes, so an open one stays open here.
        connection.execute("SELECT pg_advisory_xact_lock(7203114, 3)")
        if answered := _answered(connection, run_id, replay.decision_id):
            return answered
        row = connection.execute(
            "INSERT INTO replays"
            " (impact_run_id, decision_id, result, detail, original, control, corrected)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            [
                run_id,
                replay.decision_id,
                replay.result,
                replay.detail,
                replay.original,
                replay.control,
                replay.corrected,
            ],
        ).fetchone()
        assert row is not None
        waiting = connection.execute(
            "SELECT 1 FROM reviews r WHERE r.decision_id = %s"
            " AND NOT EXISTS (SELECT 1 FROM review_outcomes o WHERE o.review_id = r.id)",
            [replay.decision_id],
        ).fetchone()
        if replay.result == "changed" and not waiting:
            review = connection.execute(
                "INSERT INTO reviews (replay_id, decision_id) VALUES (%s, %s) RETURNING id",
                [row[0], replay.decision_id],
            ).fetchone()
            assert review is not None
            announce(connection, "decision.questioned", review[0])
    return replay
