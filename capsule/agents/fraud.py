"""The fraud agent: gather context, judge the alert, pause before a block, record the decision."""

from collections.abc import Callable
from importlib.metadata import version
from typing import Any, NotRequired, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from capsule.agents.client import Client
from capsule.agents.model import Alert, Assessment, Model, guarded
from capsule.tracing import span

NAME = "fraud-triage"
CALLER = "fraud-agent"
VERSION = "1.1.0"
NEEDS = ["avg_amount_30d", "countries_7d", "new_device", "txn_count_24h"]


POLICY_QUESTION = (
    "new phone, payments from several countries, payment frequency,"
    " unusual amount against the average, missing information"
)


class State(TypedDict):
    alert: dict[str, str]
    run_id: str
    features: NotRequired[dict[str, Any]]
    passages: NotRequired[list[dict[str, Any]]]
    receipt_ids: NotRequired[list[str]]
    assessment: NotRequired[dict[str, Any]]
    recommended: NotRequired[str]
    decision_id: NotRequired[str]


def build(client: Client, model: Model, checkpointer: BaseCheckpointSaver[Any]) -> Any:
    """The agent as a LangGraph graph. Each step can only use the tool it is given here."""

    def gather(state: State) -> dict[str, Any]:
        alert = Alert(**state["alert"])
        answer = client.get_context(
            case_id=alert.case_id,
            step="triage",
            customer_id=alert.customer_id,
            features=NEEDS,
            policy_question=POLICY_QUESTION,
            key=f"{state['run_id']}:context",
        )
        return {
            "features": answer["features"],
            "passages": answer.get("passages", []),
            "receipt_ids": [answer["receipt_id"]],
        }

    def assess(state: State) -> dict[str, Any]:
        judged = guarded(model, Alert(**state["alert"]), state["features"], state["passages"])
        return {"assessment": judged.model_dump(), "recommended": judged.outcome}

    def approve(state: State) -> dict[str, Any]:
        judged = Assessment(**state["assessment"])
        if judged.outcome != "blocked":
            return {}
        answer = interrupt({"question": "Block this payment?", **state["assessment"]})
        if answer["approved"]:
            reason = f"{judged.reason}. Block approved by {answer['by']}"
            return {"assessment": {**state["assessment"], "reason": reason}}
        reason = f"{judged.reason}. Block refused by {answer['by']}"
        return {
            "assessment": {**state["assessment"], "outcome": "escalated", "reason": reason},
        }

    def record(state: State) -> dict[str, Any]:
        judged = Assessment(**state["assessment"])
        answer = client.record_decision(
            {
                "case_id": state["alert"]["case_id"],
                "outcome": judged.outcome,
                "reason": judged.reason,
                "receipt_ids": state["receipt_ids"],
                "agent": NAME,
                "agent_version": VERSION,
                "model": model.name,
                "prompt_hash": model.prompt_hash,
                "code_version": version("time-capsule"),
                "inputs": state["alert"],
                "recommended": state["recommended"],
                "citations": judged.citations,
            },
            key=f"{state['run_id']}:decision",
        )
        return {"decision_id": answer["decision_id"]}

    def traced(name: str, step: Callable[[State], dict[str, Any]]) -> Any:
        def run(state: State) -> dict[str, Any]:
            with span(f"fraud.{name}", case_id=state["alert"]["case_id"], model=model.name):
                return step(state)

        return run

    graph = StateGraph(State)
    for name, step in [
        ("gather", gather),
        ("assess", assess),
        ("approve", approve),
        ("record", record),
    ]:
        graph.add_node(name, traced(name, step))
    graph.add_edge(START, "gather")
    graph.add_edge("gather", "assess")
    graph.add_edge("assess", "approve")
    graph.add_edge("approve", "record")
    graph.add_edge("record", END)
    return graph.compile(checkpointer=checkpointer)
