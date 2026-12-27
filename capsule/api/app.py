from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from capsule.api.auth import Caller, Tokens, needs
from capsule.api.errors import add_error_handlers, trace_id
from capsule.api.idempotency import once
from capsule.api.limits import Limiter
from capsule.database import Connection
from capsule.definitions import Context, Lock
from capsule.receipts import DecisionInput, Item, Values, record_decision, serve
from capsule.receipts.ledger import text
from capsule.signing import Signer


@dataclass(frozen=True)
class Services:
    pool: ConnectionPool[Any]
    context: Context
    values: Values
    signer: Signer
    tokens: Tokens
    limiter: Limiter


type Label = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\x00]+$")]
type Key = Annotated[
    str, Header(alias="Idempotency-Key", min_length=8, max_length=200, pattern=r"^[!-~]+$")
]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContextRequest(_Body):
    case_id: Label
    step: Label
    customer_id: Label
    features: Annotated[list[Label], Field(min_length=1, max_length=200)] | None = None


class DecisionRequest(_Body):
    case_id: Label
    outcome: Literal["cleared", "escalated", "blocked"]
    reason: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")]
    receipt_ids: Annotated[list[UUID], Field(min_length=1, max_length=50)]
    agent: Label
    agent_version: Label
    model: Label
    prompt_hash: Label
    code_version: Label


def create_app(services: Services) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        services.pool.open()
        yield
        services.pool.close()

    app = FastAPI(title="Time Capsule", version="1.0", lifespan=lifespan)
    app.state.services = services
    context_hash = Lock.of(services.context).hash
    add_error_handlers(app)

    @app.middleware("http")
    async def show_trace(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    def database() -> Iterator[Connection]:
        with services.pool.connection() as connection:
            connection.autocommit = True
            yield connection

    @app.get("/healthz", include_in_schema=False)
    def alive() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def ready(connection: Annotated[Connection, Depends(database)]) -> dict[str, str]:
        connection.execute("SELECT 1 FROM ledger LIMIT 1")
        return {"status": "ok"}

    @app.post("/v1/context", status_code=201)
    def get_context(
        body: ContextRequest,
        caller: Annotated[Caller, Depends(needs("context:read"))],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Get facts about a customer for one step of a case, with a signed receipt."""

        def work() -> tuple[int, dict[str, Any]]:
            receipt = serve(
                connection,
                services.context,
                services.values,
                services.signer,
                caller=caller.name,
                case_id=body.case_id,
                step=body.step,
                customer_id=body.customer_id,
                features=body.features,
            )
            return 201, {
                "receipt_id": str(receipt.id),
                "served_at": text(receipt.served_at),
                "context": services.context.name,
                "context_version": services.context.version,
                "features": {item.name: _typed(services.context, item) for item in receipt.items},
                "details": {
                    item.name: {"status": item.status, "age_seconds": item.age_seconds}
                    for item in receipt.items
                },
            }

        # The definition is part of the request, so changed access rules end old answers.
        request = {"context": body.model_dump(), "definition": context_hash}
        status, answer = once(connection, caller.name, key, request, work)
        return JSONResponse(answer, status)

    @app.post("/v1/decisions", status_code=201)
    def decide(
        body: DecisionRequest,
        caller: Annotated[Caller, Depends(needs("decisions:write"))],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Record a decision against the receipts it was based on."""

        def work() -> tuple[int, dict[str, Any]]:
            decision_id, decided_at = record_decision(
                connection,
                services.signer,
                caller=caller.name,
                decision=DecisionInput(**body.model_dump()),
            )
            return 201, {"decision_id": str(decision_id), "decided_at": text(decided_at)}

        request = {"decision": body.model_dump(mode="json")}
        status, answer = once(connection, caller.name, key, request, work)
        return JSONResponse(answer, status)

    return app


def _typed(context: Context, item: Item) -> int | str | bool | None:
    if item.value is None:
        return None
    match context.features[item.name].value_type:
        case "integer":
            return int(item.value)
        case "boolean":
            return item.value == "true"
        case "decimal":
            return item.value
