"""The auditor as an A2A agent, so other agents can ask it questions."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace

import httpx
from a2a.auth.user import User
from a2a.helpers import new_data_part, new_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import (
    DefaultServerCallContextBuilder,
    create_agent_card_routes,
    create_jsonrpc_routes,
)
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    Role,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool

from capsule.agents.client import ApiError
from capsule.api.auth import Tokens, needs
from capsule.api.errors import Problem, problem_response, refuse_size
from capsule.api.limits import Limiter
from capsule.auditor.agent import NAME, VERSION, Answer, Writer, ask
from capsule.auditor.tools import Records

CARD = "/.well-known/agent-card.json"
OPEN = {CARD, "/healthz"}
log = logging.getLogger(__name__)


def agent_card(url: str) -> AgentCard:
    return AgentCard(
        name=NAME,
        description="Says why an AI agent made a decision, and cites the signed receipts.",
        version=VERSION,
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(
                    scheme="bearer", bearer_format="JWT"
                )
            )
        },
        security_requirements=[
            SecurityRequirement(schemes={"bearer": StringList(list=["receipts:read"])})
        ],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[
            AgentSkill(
                id="explain-decision",
                name="Explain a decision",
                description="What the agent knew, what was true, and what has changed since.",
                tags=["audit", "receipts"],
                examples=["Why was case 1042 cleared?"],
            )
        ],
    )


@dataclass(frozen=True)
class SignedIn(User):
    name: str

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self.name


class CallerContext(DefaultServerCallContextBuilder):
    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state["token"] = request.state.token
        return context

    def build_user(self, request: Request) -> User:
        return SignedIn(request.state.caller)


@dataclass(frozen=True)
class Auditor(AgentExecutor):
    api: str
    writer: Writer
    transport: httpx.AsyncBaseTransport | None = None

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        # The caller's own token is passed on, so the answer holds only what they may read.
        records = Records(self.api, context.call_context.state["token"], self.transport)
        try:
            answer = await ask(context.get_user_input(), records, self.writer)
        except ApiError as error:
            log.warning("could not read the records: %s", error)
            answer = Answer(text=f"The records could not be read: {error}")
        data = {"decision_id": answer.decision_id, "receipt_ids": answer.receipt_ids}
        parts = [new_text_part(answer.text), new_data_part(data)]
        await event_queue.enqueue_event(
            new_message(parts, role=Role.ROLE_AGENT, context_id=context.context_id)
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("answers come at once, so there is nothing to cancel")


def create_auditor(url: str, auditor: Auditor, tokens: Tokens, limiter: Limiter) -> FastAPI:
    app = FastAPI(title="Decision auditor", openapi_url=None)
    app.state.services = SimpleNamespace(tokens=tokens, limiter=limiter)
    signed_in = needs("receipts:read")

    @app.middleware("http")
    async def sign_in(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path not in OPEN:
            if refused := refuse_size(request):
                return refused
            try:
                caller = await run_in_threadpool(signed_in, request)
            except Problem as error:
                return problem_response(request, error.status, error.title, error.headers)
            request.state.caller = caller.name
            request.state.token = request.headers["authorization"].partition(" ")[2]
        return await call_next(request)

    @app.get("/healthz")
    def alive() -> dict[str, str]:
        return {"status": "ok"}

    card = agent_card(url)
    handler = DefaultRequestHandler(auditor, InMemoryTaskStore(), card)
    app.router.routes.extend(create_agent_card_routes(card))
    app.router.routes.extend(create_jsonrpc_routes(handler, "/", context_builder=CallerContext()))
    return app
