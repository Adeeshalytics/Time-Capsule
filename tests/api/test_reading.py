from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from capsule.database import Connection
from tests.api.helpers import ask, decision, headers

pytestmark = pytest.mark.database


def test_explaining_a_decision(client: TestClient) -> None:
    receipt = ask(client)["receipt_id"]
    made = client.post("/v1/decisions", json=decision(receipt), headers=headers()).json()
    path = f"/v1/decisions/{made['decision_id']}/explain"
    answer = client.get(path, headers=headers("auditor")).json()
    assert answer["genuine"]
    assert {f["name"]: (f["served"], f["known"], f["true"]) for f in answer["features"]}[
        "txn_count_24h"
    ] == ("1", "1", "1")
    assert client.get(path, headers=headers("fraud-agent")).status_code == 403
    assert client.get(path, headers=headers("auditor", "context:read")).status_code == 403
    nothing = "/v1/decisions/00000000-0000-4000-8000-000000000000/explain"
    assert client.get(nothing, headers=headers("auditor")).status_code == 404


def test_the_future_cannot_be_read(client: TestClient) -> None:
    body = {"customer_id": "c1", "happened_before": "2999-01-01T00:00:00Z"}
    answer = client.post("/v1/context/as-of", json=body, headers=headers("auditor"))
    assert answer.status_code == 422
    assert "future" in answer.json()["title"]


def test_reading_the_past_is_recorded_but_cannot_support_a_decision(
    client: TestClient, connection: Connection
) -> None:
    row = connection.execute("SELECT clock_timestamp()").fetchone()
    assert row is not None
    now = row[0]
    body = {"customer_id": "c1", "happened_before": now.isoformat()}
    answer = client.post("/v1/context/as-of", json=body, headers=headers("auditor"))
    assert answer.status_code == 201
    assert answer.json()["features"]["txn_count_24h"] == "1"
    earlier = body | {"known_at": (now - timedelta(days=1)).isoformat()}
    before = client.post("/v1/context/as-of", json=earlier, headers=headers("auditor")).json()
    assert before["features"]["txn_count_24h"] is None
    row = connection.execute("SELECT count(*) FROM ledger WHERE kind = 'past_reading'").fetchone()
    assert row == (2,)
    reading = answer.json()["reading_id"]
    refused = client.post("/v1/decisions", json=decision(reading), headers=headers("auditor"))
    assert refused.status_code == 409
    assert client.post("/v1/context/as-of", json=body, headers=headers()).status_code == 403
