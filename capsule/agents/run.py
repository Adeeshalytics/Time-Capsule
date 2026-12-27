"""Running the fraud agent, with progress saved so an approval can wait for days."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from langgraph.types import Command

from capsule.agents.client import ContextClient
from capsule.agents.fraud import build
from capsule.agents.model import Alert, Model

SCHEMA = "agents"


class NotWaiting(LookupError):
    pass


@dataclass(frozen=True)
class Progress:
    case_id: str
    outcome: str
    reason: str
    decision_id: str | None
    """None while the agent waits for a person."""


@dataclass(frozen=True)
class FraudAgent:
    graph: Any

    def run(self, alert: Alert) -> Progress:
        """Decide an alert. A case that was already started carries on where it stopped."""
        thread = _thread(alert.case_id)
        state = self.graph.get_state(thread)
        if not state.values:
            start = {"alert": alert.model_dump(), "run_id": f"fraud:{alert.case_id}"}
            self.graph.invoke(start, thread)
        elif state.next and not state.interrupts:
            self.graph.invoke(None, thread)
        return self._progress(alert.case_id)

    def answer(self, case_id: str, *, approved: bool, by: str) -> Progress:
        """Give a person's answer to a proposed block."""
        thread = _thread(case_id)
        if not self.graph.get_state(thread).interrupts:
            raise NotWaiting(case_id)
        self.graph.invoke(Command(resume={"approved": approved, "by": by}), thread)
        return self._progress(case_id)

    def waiting(self) -> list[Progress]:
        cases = {c.config["configurable"]["thread_id"] for c in self.graph.checkpointer.list(None)}
        return [
            self._progress(case_id)
            for case_id in sorted(cases)
            if self.graph.get_state(_thread(case_id)).interrupts
        ]

    def _progress(self, case_id: str) -> Progress:
        values = self.graph.get_state(_thread(case_id)).values
        judged = values["assessment"]
        return Progress(case_id, judged["outcome"], judged["reason"], values.get("decision_id"))


def _thread(case_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": case_id}}


@contextmanager
def open_agent(database: str, api: str, token: str, model: Model) -> Iterator[FraudAgent]:
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row

    connection: Any = psycopg.connect(
        database, autocommit=True, prepare_threshold=0, row_factory=dict_row
    )
    headers = {"Authorization": f"Bearer {token}"}
    with connection, httpx.Client(base_url=api, headers=headers, timeout=30) as http:
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        connection.execute(f"SET search_path = {SCHEMA}")
        saver = PostgresSaver(connection)
        saver.setup()
        yield FraudAgent(build(ContextClient(http), model, saver))


def client_token(api_token: str | None) -> str | None:
    """A token given directly, or one from Keycloak for the client set in the environment."""
    client_id = os.environ.get("CAPSULE_CLIENT_ID")
    if api_token or not client_id:
        return api_token
    response = httpx.post(
        f"{os.environ['CAPSULE_ISSUER']}/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": os.environ["CAPSULE_CLIENT_SECRET"],
        },
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


def read_alerts(data: list[dict[str, Any]]) -> list[Alert]:
    """Alerts as the bank sends them."""
    return [
        Alert(
            case_id=alert["caseId"],
            customer_id=alert["customerId"],
            transaction_id=alert["transactionId"],
            amount_lkr=alert["amountLkr"],
        )
        for alert in data
    ]
