"""How agents reach the Context API."""

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from capsule.tracing import trace_headers


class ApiError(RuntimeError):
    pass


class Client(Protocol):
    """The two things an agent can do: ask for context, and record what it decided."""

    def get_context(
        self,
        *,
        case_id: str,
        step: str,
        customer_id: str,
        features: list[str],
        policy_question: str,
        key: str,
    ) -> dict[str, Any]: ...

    def record_decision(self, decision: dict[str, Any], key: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ContextClient:
    http: httpx.Client
    """Set up with the API's address and an Authorization header."""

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
        body = {
            "case_id": case_id,
            "step": step,
            "customer_id": customer_id,
            "features": features,
            "policy_question": policy_question,
        }
        return self._post("/v1/context", body, key)

    def record_decision(self, decision: dict[str, Any], key: str) -> dict[str, Any]:
        return self._post("/v1/decisions", decision, key)

    def _post(self, path: str, body: dict[str, Any], key: str) -> dict[str, Any]:
        headers = {"Idempotency-Key": key} | trace_headers()
        try:
            response = self.http.post(path, json=body, headers=headers)
        except httpx.TransportError as error:
            raise ApiError(f"cannot reach {self.http.base_url}: {error}") from error
        if response.is_error:
            raise ApiError(f"{path} answered {response.status_code}: {response.text}")
        answer: dict[str, Any] = response.json()
        return answer
