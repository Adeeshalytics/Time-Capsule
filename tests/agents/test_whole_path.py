from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from capsule.agents.client import ContextClient
from capsule.agents.fraud import build
from capsule.agents.model import Alert, RulesModel
from capsule.database import Connection
from capsule.explain import explain, latest_decision
from capsule.signing import Signer
from tests.api.conftest import client, services  # noqa: F401
from tests.api.helpers import headers

pytestmark = pytest.mark.database


def test_the_agent_decides_through_the_api(
    client: TestClient,  # noqa: F811
    connection: Connection,
    signer: Signer,
) -> None:
    client.headers["Authorization"] = headers()["Authorization"]
    graph = build(ContextClient(cast(Any, client)), RulesModel(), InMemorySaver())
    alert = Alert(case_id="case-9", customer_id="c1", transaction_id="t1", amount_lkr="500.00")
    start = {"alert": alert.model_dump(), "run_id": "run-00001"}
    first = graph.invoke(start, {"configurable": {"thread_id": "a"}})
    again = graph.invoke(start, {"configurable": {"thread_id": "b"}})
    assert first["decision_id"] == again["decision_id"]
    explanation = explain(connection, latest_decision(connection, "case-9"), signer.verifier)
    assert explanation.outcome == "escalated"
    assert "new_device" in explanation.reason
    assert explanation.genuine
