import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_data_parts, get_message_text, new_text_message
from a2a.types import Role, SendMessageRequest
from fastapi.testclient import TestClient
from mcp import Client

from capsule.api.limits import MemoryLimiter
from capsule.auditor import Answer, ChatWriter, PlainWriter, Records, Writer, ask, tool_server
from capsule.auditor.server import Auditor, create_auditor
from capsule.database import Connection
from tests.api.conftest import client, services  # noqa: F401
from tests.api.helpers import TOKENS, decision, headers
from tests.api.helpers import ask as get_context

pytestmark = pytest.mark.database

API = "http://api"
URL = "http://auditor/"


def token(caller: str = "auditor", *scopes: str) -> str:
    return TOKENS.issue(caller, list(scopes or ["receipts:read"]), timedelta(minutes=5))


@pytest.fixture
def cleared(client: TestClient) -> dict[str, str]:  # noqa: F811
    receipt = get_context(client, case_id="case-1042", policy_question="new phone")["receipt_id"]
    body = decision(receipt, case_id="case-1042")
    made = client.post("/v1/decisions", json=body, headers=headers()).json()
    return {"receipt": receipt, "decision": made["decision_id"]}


type Asker = Callable[..., Answer]


@pytest.fixture
def auditor(client: TestClient) -> Asker:  # noqa: F811
    def run(question: str, writer: Writer | None = None, caller: str = "auditor") -> Answer:
        records = Records(API, token(caller), httpx.ASGITransport(client.app))
        return asyncio.run(ask(question, records, writer))

    return run


@pytest.mark.parametrize(
    "question",
    ["why was case 1042 cleared?", "Why was CASE-1042 cleared", "explain case #1042 please"],
)
def test_an_answer_cites_its_receipt(
    auditor: Asker, cleared: dict[str, str], question: str
) -> None:
    answer = auditor(question)
    assert answer.receipt_ids == [cleared["receipt"]]
    assert answer.decision_id == cleared["decision"]
    assert cleared["receipt"] in answer.text
    assert "was cleared by fraud-triage" in answer.text
    assert "txn_count_24h = 1" in answer.text
    assert "new_device = unknown" in answer.text


def test_a_decision_can_be_named_directly(auditor: Asker, cleared: dict[str, str]) -> None:
    assert auditor(f"explain {cleared['decision']}").receipt_ids == [cleared["receipt"]]


def test_without_a_receipt_it_says_so(auditor: Asker, cleared: dict[str, str]) -> None:
    answer = auditor("why was case 7 blocked?")
    assert "No receipt exists" in answer.text
    assert answer.receipt_ids == []


@pytest.mark.parametrize("question", ["hello", "", "compare case 1 and case 2", "case 1" * 500])
def test_unclear_questions_get_no_made_up_answer(auditor: Asker, question: str) -> None:
    assert auditor(question).decision_id is None


class Inventing:
    def __init__(self, answer: Answer) -> None:
        self.answer = answer

    def write(self, question: str, record: dict[str, Any]) -> Answer:
        return self.answer


@pytest.mark.parametrize(
    "answer",
    [
        Answer(text="It was fine."),
        Answer(text="It was fine.", receipt_ids=[str(uuid4())]),
        Answer(text=f"See receipt {uuid4()}."),
    ],
)
def test_an_answer_with_made_up_citations_is_replaced(
    auditor: Asker, cleared: dict[str, str], answer: Answer
) -> None:
    found = auditor("why was case 1042 cleared?", Inventing(answer))
    assert found.receipt_ids == [cleared["receipt"]]
    assert "was cleared by fraud-triage" in found.text


def test_a_chat_model_gets_the_record_as_data(auditor: Asker, cleared: dict[str, str]) -> None:
    class Chat:
        def with_structured_output(self, _: type) -> "Chat":
            return self

        def invoke(self, messages: list[tuple[str, str]]) -> dict[str, Any]:
            assert "never" in messages[0][1] and cleared["receipt"] in messages[1][1]
            return {"text": "Nothing was unusual.", "receipt_ids": [cleared["receipt"]]}

    found = auditor("why was case 1042 cleared?", ChatWriter("fake", Chat()))
    assert found.text == f"Nothing was unusual.\nReceipts: {cleared['receipt']}"


def test_a_changed_record_carries_a_warning(
    auditor: Asker, cleared: dict[str, str], connection: Connection
) -> None:
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            "UPDATE ledger SET body = jsonb_set(body, '{reason}', '\"changed\"')"
            " WHERE kind = 'decision'"
        )
    assert auditor("why was case 1042 cleared?").text.startswith("WARNING")


def test_the_tools_can_only_read(client: TestClient) -> None:  # noqa: F811
    async def listed() -> list[Any]:
        records = Records(API, token(), httpx.ASGITransport(client.app))
        async with Client(tool_server(records)) as tools:
            return list((await tools.list_tools()).tools)

    tools = asyncio.run(listed())
    assert {tool.name for tool in tools} == {"find_decisions", "explain_decision"}
    assert all(tool.annotations.read_only_hint for tool in tools)


async def send(client: TestClient, sent: str | None, question: str) -> tuple[str, Any]:  # noqa: F811
    served = create_auditor(
        URL,
        Auditor(API, PlainWriter(), httpx.ASGITransport(client.app)),
        TOKENS,
        MemoryLimiter(100),
    )
    auth = {"Authorization": f"Bearer {sent}"} if sent else {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(served), headers=auth) as http:
        agent = await create_client(URL, ClientConfig(streaming=False, httpx_client=http))
        message = new_text_message(question, role=Role.ROLE_USER)
        async for event in agent.send_message(SendMessageRequest(message=message)):
            (found,) = get_data_parts(event.message.parts)
            return get_message_text(event.message), found
    raise AssertionError("no answer")


def test_another_agent_gets_a_cited_answer(
    client: TestClient,  # noqa: F811
    cleared: dict[str, str],
) -> None:
    text, data = asyncio.run(send(client, token(), "why was case 1042 cleared?"))
    assert cleared["receipt"] in text
    assert data == {"decision_id": cleared["decision"], "receipt_ids": [cleared["receipt"]]}


def test_a_caller_learns_only_what_they_may_read(
    client: TestClient,  # noqa: F811
    cleared: dict[str, str],
) -> None:
    question = "why was case 1042 cleared?"
    text, data = asyncio.run(send(client, token("fraud-agent"), question))
    assert "could not be read" in text and cleared["receipt"] not in text
    assert data["receipt_ids"] == []
    for refused in (None, "nonsense", token("auditor", "context:read")):
        with pytest.raises(Exception, match=r"40[13]"):
            asyncio.run(send(client, refused, question))
