from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from capsule.database import Connection
from capsule.policies import WordHashes, add_version, apply_access, read_policy, set_access
from tests.api.helpers import ask, decision, headers
from tests.features.helpers import CONTEXT

pytestmark = pytest.mark.database

ASKED = {"case_id": "case-1", "step": "triage", "customer_id": "c1", "policy_question": "new phone"}


@pytest.fixture(autouse=True)
def library(connection: Connection) -> None:
    for path in sorted(Path("policies").glob("*.md")):
        add_version(connection, read_policy(path), WordHashes())
    apply_access(connection, CONTEXT)


def test_only_shown_passages_can_be_cited(client: TestClient) -> None:
    answer = ask(client, policy_question="new phone")
    best = answer["passages"][0]
    assert (best["section"], best["version"]) == ("New phones", 2)
    body = decision(answer["receipt_id"], citations=[best["id"], "made-up"])
    made = client.post("/v1/decisions", json=body, headers=headers()).json()
    path = f"/v1/decisions/{made['decision_id']}/explain"
    found = client.get(path, headers=headers("auditor")).json()
    assert [p["section"] for p in found["passages"] if p["cited"]] == ["New phones"]
    assert found["dropped_citations"] == ["made-up"]
    assert found["passages"][0]["content"]
    hidden = client.get(path, headers=headers("operator")).json()
    assert {p["content"] for p in hidden["passages"]} == {None}


def test_no_question_gives_no_passages(client: TestClient) -> None:
    assert ask(client)["passages"] == []


def test_a_saved_answer_ends_with_the_access(client: TestClient, connection: Connection) -> None:
    same = headers(key="the-same-key")
    assert client.post("/v1/context", json=ASKED, headers=same).json()["passages"]
    set_access(connection, "fraud-agent", "fraud-policy", allowed=False)
    assert client.post("/v1/context", json=ASKED, headers=same).status_code == 422
    assert client.post("/v1/context", json=ASKED, headers=headers()).json()["passages"] == []
