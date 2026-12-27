import json

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from capsule.agents.fraud import build
from capsule.agents.model import Alert, Assessment, RulesModel
from capsule.agents.run import FraudAgent, NotWaiting, open_agent
from tests.agents.test_fraud import FakeClient

UNUSUAL = {"avg_amount_30d": "1", "txn_count_24h": 1, "countries_7d": 1, "new_device": True}
ALERT = Alert(case_id="case-1", customer_id="c1", transaction_id="t1", amount_lkr="900.00")


def test_a_case_is_decided_once() -> None:
    client = FakeClient(UNUSUAL | {"new_device": False, "avg_amount_30d": "900.00"})
    agent = FraudAgent(build(client, RulesModel(), InMemorySaver()))  # type: ignore[arg-type]
    assert agent.run(ALERT) == agent.run(ALERT)
    assert len(client.calls) == 2
    with pytest.raises(NotWaiting):
        agent.answer("case-1", approved=True, by="asha")


def test_a_run_that_failed_carries_on() -> None:
    class Unreliable(RulesModel):
        failures = 1

        def assess(self, *args: object) -> Assessment:
            if self.failures:
                self.failures -= 1
                raise TimeoutError
            return super().assess(*args)  # type: ignore[arg-type]

    client = FakeClient(UNUSUAL | {"new_device": False})
    agent = FraudAgent(build(client, Unreliable(), InMemorySaver()))  # type: ignore[arg-type]
    with pytest.raises(TimeoutError):
        agent.run(ALERT)
    assert agent.run(ALERT).decision_id == "decision-1"
    assert [call[0] for call in client.calls] == ["context", "decision"]


@pytest.mark.database
def test_an_approval_can_wait_through_a_restart(
    fresh_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = []

    def api(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path == "/v1/context":
            return httpx.Response(201, json={"features": UNUSUAL, "receipt_id": "r1"})
        recorded.append(body)
        return httpx.Response(201, json={"decision_id": "d1"})

    real = httpx.Client
    monkeypatch.setattr(
        "capsule.agents.run.httpx.Client",
        lambda **options: real(transport=httpx.MockTransport(api), **options),
    )
    with open_agent(fresh_url, "http://api", "token", RulesModel()) as agent:
        assert agent.run(ALERT).decision_id is None
        assert agent.run(ALERT).decision_id is None, "asking again must not approve it"
    assert recorded == []
    with open_agent(fresh_url, "http://api", "token", RulesModel()) as agent:
        assert [p.case_id for p in agent.waiting()] == ["case-1"]
        assert agent.answer("case-1", approved=False, by="asha").outcome == "escalated"
        assert agent.waiting() == []
    assert (recorded[0]["outcome"], recorded[0]["recommended"]) == ("escalated", "blocked")
