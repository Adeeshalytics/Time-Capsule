from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from capsule.agents.model import RulesModel
from capsule.api.app import Services
from capsule.database import Connection, app_url
from capsule.features import refresh
from capsule.signing import Signer
from capsule.verify import verify_ledger
from capsule.work import Worker, handlers, submit
from tests.api.helpers import headers
from tests.explain.test_explain import phone
from tests.features.helpers import CONTEXT
from tests.history.helpers import add
from tests.impact.helpers import ALERTS, decide_alert

pytestmark = pytest.mark.database


@pytest.fixture
def worker(fresh_url: str, signer: Signer) -> Worker:
    return Worker(app_url(fresh_url), handlers(RulesModel, signer.verifier))


def test_from_a_late_fact_to_a_resolved_review(
    client: TestClient, connection: Connection, signer: Signer, worker: Worker
) -> None:
    add(connection, signer, phone("d1", 9000, "a"))
    refresh(connection, CONTEXT)
    alert = ALERTS[0].model_copy(update={"customer_id": "c1", "amount_lkr": "500.00"})
    decide_alert(connection, signer, alert)
    late = add(connection, signer, phone("d2", 30, "b")).facts[0]
    reviewer = "reviewer"

    def run(path: str, body: dict[str, Any]) -> dict[str, Any]:
        started = client.post(path, json=body, headers=headers(reviewer))
        assert started.status_code == 202
        place = started.headers["location"]
        assert client.get(place, headers=headers(reviewer)).json()["status"] == "queued"
        assert worker.do_one()
        assert client.get(place, headers=headers("operator")).status_code == 404
        job = client.get(place, headers=headers(reviewer)).json()
        assert job["status"] == "done", job
        result: dict[str, Any] = job["result"]
        return result

    impact = run("/v1/impact", {"change": str(late.fact_id)})
    assert len(impact["affected"]) == 1
    replayed = run("/v1/replays", {"impact_run_id": impact["impact_run_id"]})
    assert replayed["changed"] == impact["affected"]
    (review,) = client.get("/v1/reviews", headers=headers(reviewer)).json()["reviews"]
    path = f"/v1/reviews/{review['id']}/resolve"
    body = {"resolution": "reopened", "by": "asha", "reason": "a new phone"}
    assert client.post(path, json=body, headers=headers(reviewer)).status_code == 201
    assert client.post(path, json=body, headers=headers(reviewer)).status_code == 409
    assert client.get("/v1/reviews", headers=headers(reviewer)).json() == {"reviews": []}
    assert verify_ledger(connection, signer.verifier) == []


def test_a_wrong_request_fails_at_once(connection: Connection, worker: Worker) -> None:
    submit(connection, "replay", {"impact_run_id": str(uuid4())}, "reviewer")
    submit(connection, "impact", {"change": "no-such-batch"}, "reviewer")
    assert (worker.do_one(), worker.do_one(), worker.do_one()) == (True, True, False)
    rows = connection.execute("SELECT status, attempts FROM jobs").fetchall()
    assert rows == [("failed", 1), ("failed", 1)]


def test_a_job_that_keeps_failing_is_given_up(connection: Connection, fresh_url: str) -> None:
    def broken(*_: Any) -> dict[str, Any]:
        raise RuntimeError("secret detail")

    submit(connection, "impact", {}, "reviewer")
    worker = Worker(fresh_url, {"impact": broken})
    assert [worker.do_one() for _ in range(4)] == [True, True, True, False]
    row = connection.execute("SELECT status, attempts, result::text FROM jobs").fetchone()
    assert row is not None
    assert row[:2] == ("failed", 3)
    assert "secret" not in row[2]


def test_scopes(client: TestClient, services: Services) -> None:
    impact = client.post("/v1/impact", json={"change": "x"}, headers=headers("fraud-agent"))
    assert impact.status_code == 403
    for path in ("/v1/reviews", "/v1/quarantine", f"/v1/jobs/{uuid4()}"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=headers("x", "context:read")).status_code == 403
    assert client.get("/v1/quarantine", headers=headers("operator")).json() == {"held": []}
