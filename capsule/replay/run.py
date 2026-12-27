"""Running a past decision again, first as it was and then with corrected facts."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import Any, Literal
from uuid import UUID

from langgraph.checkpoint.memory import InMemorySaver

from capsule.agents.fraud import NAME, VERSION, build
from capsule.agents.model import Alert, Model
from capsule.database import Connection
from capsule.definitions.models import Feature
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
    decisions: list[dict[str, Any]] = field(default_factory=list)

    def get_context(
        self, *, case_id: str, step: str, customer_id: str, features: list[str], key: str
    ) -> dict[str, Any]:
        if missing := sorted(set(features) - self.features.keys()):
            raise CannotReplay(f"the receipts do not hold {', '.join(missing)}")
        return {
            "features": {name: self.features[name] for name in features},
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
) -> list[Replay]:
    """Replay every decision an impact run found. Those that change go to a person."""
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
        replay = replay_decision(connection, decision_id, corrected, model, verifier)
        _save(connection, run_id, replay)
        on_result(replay)
        replays.append(replay)
    return replays


def replay_decision(
    connection: Connection,
    decision_id: UUID,
    corrections: Mapping[str, str | None],
    model: Model,
    verifier: Verifier,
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
        control += [_run(alert, values, model) for _ in range(TIMES)]
        if set(control) != {original}:
            return finish("inconclusive", f"the original facts gave {_list(control)}")
        fixed = values | {name: typed(v, types[name]) for name, v in corrections.items()}
        corrected += [_run(alert, fixed, model) for _ in range(TIMES)]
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


def _run(alert: Alert, values: Values, model: Model) -> str:
    """What the agent recommends, using the same graph that made the decision."""
    client = RecordedClient(values)
    graph = build(client, model, InMemorySaver())
    start = {"alert": alert.model_dump(), "run_id": "replay"}
    state = graph.invoke(start, {"configurable": {"thread_id": "replay"}})
    return str(state["recommended"])


def _list(outcomes: Sequence[str]) -> str:
    return ", ".join(outcomes)


def _save(connection: Connection, run_id: UUID, replay: Replay) -> None:
    with connection.transaction():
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
        if replay.result == "changed":
            connection.execute(
                "INSERT INTO reviews (replay_id, decision_id) VALUES (%s, %s)",
                [row[0], replay.decision_id],
            )
