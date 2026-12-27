import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from capsule.api.app import Services, create_app
from capsule.api.auth import LocalTokens
from capsule.api.errors import Problem
from capsule.api.limits import MemoryLimiter
from capsule.database import Connection
from tests.api.helpers import TOKENS, ask, decision, headers

pytestmark = pytest.mark.database

BODY = {"case_id": "case-1", "step": "triage", "customer_id": "c1"}


def receipts(connection: Connection) -> int:
    row = connection.execute("SELECT count(*) FROM ledger WHERE kind = 'receipt'").fetchone()
    assert row is not None
    return int(row[0])


def test_context_arrives_typed_and_with_a_receipt(client: TestClient) -> None:
    answer = ask(client)
    assert answer["features"] == {
        "avg_amount_30d": "500.00",
        "countries_7d": 1,
        "new_device": None,
        "txn_count_24h": 1,
    }
    assert answer["details"]["new_device"]["status"] == "missing"
    response = client.post("/v1/decisions", json=decision(answer["receipt_id"]), headers=headers())
    assert response.status_code == 201


def test_a_decision_without_a_valid_receipt_is_refused(client: TestClient) -> None:
    receipt = ask(client)["receipt_id"]
    unknown = "00000000-0000-4000-8000-000000000000"
    for body, status in [
        (decision(unknown), 409),
        (decision(receipt, case_id="case-2"), 409),
        (decision(), 422),
        (decision(receipt, outcome="approved"), 422),
    ]:
        assert client.post("/v1/decisions", json=body, headers=headers()).status_code == status


@pytest.mark.parametrize("path", ["/v1/context", "/v1/decisions"])
def test_sign_in_is_required(client: TestClient, path: str) -> None:
    expired = TOKENS.issue("fraud-agent", ["context:read"], timedelta(minutes=-5))
    other_key = LocalTokens.from_secret(b"other").issue(
        "fraud-agent", ["context:read"], timedelta(minutes=5)
    )
    unsigned = "eyJhbGciOiJub25lIn0.eyJhenAiOiJmcmF1ZC1hZ2VudCJ9."
    for value in [
        "",
        "Bearer",
        "Basic abc",
        *(f"Bearer {t}" for t in (expired, other_key, unsigned)),
    ]:
        response = client.post(path, json=BODY, headers={"Authorization": value})
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")
    wrong = client.post(path, json=BODY, headers=headers("fraud-agent", "receipts:read"))
    assert wrong.status_code == 403


def test_the_same_request_is_answered_once(client: TestClient, connection: Connection) -> None:
    same = headers(key="the-same-key")
    with ThreadPoolExecutor(6) as pool:
        answers = list(
            pool.map(lambda _: client.post("/v1/context", json=BODY, headers=same), range(6))
        )
    assert {a.status_code for a in answers} == {201}
    assert len({a.json()["receipt_id"] for a in answers}) == 1
    assert receipts(connection) == 1
    other = client.post("/v1/context", json=BODY | {"step": "review"}, headers=same)
    assert other.status_code == 422
    another_caller = headers("auditor", key="the-same-key")
    answer = client.post("/v1/context", json=BODY, headers=another_caller).json()
    assert set(answer["features"].values()) == {None}


def test_a_changed_definition_ends_old_answers(client: TestClient, services: Services) -> None:
    same = headers(key="the-same-key")
    assert client.post("/v1/context", json=BODY, headers=same).status_code == 201
    revoked = services.context.model_copy(update={"access": {}})
    pool = type(services.pool)(services.pool.conninfo, min_size=1, open=False)
    with TestClient(create_app(replace(services, context=revoked, pool=pool))) as later:
        assert later.post("/v1/context", json=BODY, headers=same).status_code == 422
        answer = later.post("/v1/context", json=BODY, headers=headers()).json()
    assert set(answer["features"].values()) == {None}


@pytest.mark.parametrize(
    "body",
    [
        {},
        BODY | {"customer_id": ""},
        BODY | {"customer_id": "Nimali\x00"},
        BODY | {"features": ["shoe_size"]},
        BODY | {"features": []},
        BODY | {"name": "Nimali"},
    ],
)
def test_bad_requests_share_one_error_shape(client: TestClient, body: dict[str, Any]) -> None:
    response = client.post("/v1/context", json=body, headers=headers())
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert problem["status"] == 422
    assert problem["trace_id"] == response.headers["x-trace-id"]
    assert "Nimali" not in json.dumps(problem)


def test_a_post_needs_an_idempotency_key(client: TestClient) -> None:
    signed_in = {"Authorization": headers()["Authorization"]}
    assert client.post("/v1/context", json=BODY, headers=signed_in).status_code == 422


def test_the_callers_trace_is_kept(client: TestClient) -> None:
    trace = "0af7651916cd43dd8448eb211c80319c"
    parent = {"traceparent": f"00-{trace}-b7ad6b7169203331-01"}
    assert client.get("/nowhere", headers=parent).json()["trace_id"] == trace


@pytest.mark.parametrize("table", ["ledger", "receipts", "receipt_items", "idempotency"])
def test_no_data_leaves_when_saving_fails(
    client: TestClient, connection: Connection, table: str
) -> None:
    connection.execute(f"ALTER TABLE {table} ADD CHECK (false) NOT VALID".encode())
    response = client.post("/v1/context", json=BODY, headers=headers())
    assert response.status_code == 503
    assert set(response.json()) == {"type", "title", "status", "trace_id"}
    assert receipts(connection) == 0


def test_no_data_leaves_when_the_commit_itself_fails(
    client: TestClient, connection: Connection
) -> None:
    connection.execute(
        "CREATE FUNCTION fail() RETURNS trigger LANGUAGE plpgsql AS"
        " $$ BEGIN RAISE EXCEPTION 'disk full'; END $$"
    )
    connection.execute(
        "CREATE CONSTRAINT TRIGGER fail AFTER INSERT ON ledger"
        " DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail()"
    )
    response = client.post("/v1/context", json=BODY, headers=headers())
    assert response.status_code == 503
    assert "500.00" not in response.text
    assert receipts(connection) == 0


def test_each_caller_has_its_own_limit() -> None:
    now = [30.0]
    limiter = MemoryLimiter(2, clock=lambda: now[0])
    limiter.check("a")
    limiter.check("a")
    with pytest.raises(Problem) as refused:
        limiter.check("a")
    assert (refused.value.status, refused.value.headers) == (429, {"Retry-After": "30"})
    limiter.check("b")
    now[0] = 60.0
    limiter.check("a")
