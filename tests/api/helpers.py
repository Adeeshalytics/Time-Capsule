from datetime import timedelta
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

from capsule.api.auth import SCOPES, LocalTokens

TOKENS = LocalTokens.from_secret(b"test")


def headers(caller: str = "fraud-agent", *scopes: str, key: str | None = None) -> dict[str, str]:
    token = TOKENS.issue(caller, list(scopes or SCOPES), timedelta(minutes=5))
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key or uuid4().hex}


def ask(client: TestClient, **changes: Any) -> dict[str, Any]:
    body = {"case_id": "case-1", "step": "triage", "customer_id": "c1"} | changes
    response = client.post("/v1/context", json=body, headers=headers())
    assert response.status_code == 201, response.text
    answer: dict[str, Any] = response.json()
    return answer


def decision(*receipts: str, **changes: Any) -> dict[str, Any]:
    return {
        "case_id": "case-1",
        "outcome": "cleared",
        "reason": "nothing unusual",
        "receipt_ids": list(receipts),
        "agent": "fraud-triage",
        "agent_version": "1.0.0",
        "model": "rules",
        "prompt_hash": "none",
        "code_version": "test",
    } | changes
