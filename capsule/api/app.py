import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from capsule.api.auth import Caller, Tokens, needs
from capsule.api.errors import Problem, add_error_handlers, refuse_size, trace_id
from capsule.api.idempotency import once
from capsule.api.limits import Limiter
from capsule.database import Connection
from capsule.definitions import Context, Lock
from capsule.explain import explain, read_past, timeline
from capsule.history import Fact
from capsule.metrics import REQUESTS, SERVED
from capsule.notices import NoticeKey, subscribe, unsubscribe
from capsule.policies import Embedder, WordHashes, readable_documents
from capsule.receipts import DecisionInput, Values, record_decision, serve
from capsule.receipts.ledger import text
from capsule.replay.reviews import open_reviews, resolve
from capsule.signing import Signer
from capsule.tracing import span
from capsule.work import read_job, submit


@dataclass(frozen=True)
class Services:
    pool: ConnectionPool[Any]
    context: Context
    values: Values
    signer: Signer
    tokens: Tokens
    limiter: Limiter
    embedder: Embedder = field(default_factory=WordHashes)
    notice_hosts: frozenset[str] = frozenset()
    """Hosts that recall notices may be sent to."""
    screen: Path | None = None
    """The built review screen, if this server should show it."""

    @property
    def notice_key(self) -> NoticeKey:
        return NoticeKey.from_secret(self.signer.key.private_bytes_raw())


SCREEN_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self';"
    " base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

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
    policy_question: Annotated[str, Field(min_length=1, max_length=1000)] | None = None
    """What to look up in the policies this caller may read."""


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
    citations: Annotated[list[Label], Field(max_length=50)] = []
    inputs: Annotated[dict[Label, Label], Field(max_length=50)] = {}
    recommended: Literal["cleared", "escalated", "blocked"] | None = None


class PastRequest(_Body):
    customer_id: Label
    happened_before: AwareDatetime
    known_at: AwareDatetime | None = None
    """When to stand. The default is the same moment as `happened_before`."""
    features: Annotated[list[Label], Field(min_length=1, max_length=200)] | None = None


class ImpactRequest(_Body):
    change: Label
    """A batch hash, an ingestion run ID or a fact ID."""


class ReplayRequest(_Body):
    impact_run_id: UUID


class ResolveRequest(_Body):
    resolution: Literal["accepted", "reopened"]
    by: Label
    reason: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")]


class SubscribeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"^[!-~]+$")]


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
        if refused := refuse_size(request):
            return refused
        started = time.perf_counter()
        with span(f"api {request.method}", request.headers, trace=trace_id(request)):
            response = await call_next(request)
        # The route's pattern, since real paths hold IDs and would make endless series.
        route = getattr(request.scope.get("route"), "path", "other")
        REQUESTS.labels(request.method, route, response.status_code).observe(
            time.perf_counter() - started
        )
        response.headers["X-Trace-Id"] = trace_id(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/review"):
            response.headers["Content-Security-Policy"] = SCREEN_POLICY
            response.headers["Referrer-Policy"] = "no-referrer"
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
                policy_question=body.policy_question,
                embedder=services.embedder,
            )
            for item in receipt.items:
                SERVED.labels(item.name, item.status).inc()
            return 201, {
                "receipt_id": str(receipt.id),
                "served_at": text(receipt.served_at),
                "context": services.context.name,
                "context_version": services.context.version,
                "features": {item.name: item.typed(services.context) for item in receipt.items},
                "details": {
                    item.name: {"status": item.status, "age_seconds": item.age_seconds}
                    for item in receipt.items
                },
                "passages": [
                    {
                        "id": str(passage.id),
                        "document": passage.document,
                        "version": passage.version,
                        "section": passage.section,
                        "content": passage.content,
                    }
                    for passage in receipt.passages
                ],
            }

        # Access is part of the request, so changing it ends old answers.
        request = {
            "context": body.model_dump(),
            "definition": context_hash,
            "documents": readable_documents(connection, caller.name),
        }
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

    def reader(caller: Annotated[Caller, Depends(needs("receipts:read"))]) -> Caller:
        """A caller that both the sign-in service and the context file let read receipts."""
        if not services.context.reads_receipts(caller.name):
            raise Problem(403, "This caller may not read receipts")
        return caller

    @app.get("/v1/decisions/{decision_id}/explain")
    def explain_decision(
        decision_id: UUID,
        caller: Annotated[Caller, Depends(reader)],
        connection: Annotated[Connection, Depends(database)],
    ) -> dict[str, Any]:
        """What the agent was given, what was known, and what was true."""
        found = explain(connection, decision_id, services.signer.verifier)
        readable = readable_documents(connection, caller.name)
        return {
            **{k: v for k, v in asdict(found).items() if k not in ("features", "passages")},
            "passages": [
                {**asdict(p), "content": p.content if p.document in readable else None}
                for p in found.passages
            ],
            "features": [
                {**asdict(f), "facts": [_fact(fact) for fact in f.facts]} for f in found.features
            ],
        }

    @app.get("/v1/decisions/{decision_id}/timeline")
    def decision_timeline(
        decision_id: UUID,
        _: Annotated[Caller, Depends(reader)],
        connection: Annotated[Connection, Depends(database)],
    ) -> dict[str, Any]:
        """How the facts behind a decision looked each time records arrived."""
        moments = timeline(connection, decision_id)
        return {
            "moments": [{**asdict(m), "facts": [_fact(fact) for fact in m.facts]} for m in moments]
        }

    @app.get("/v1/cases/{case_id}/decisions")
    def case_decisions(
        case_id: Label,
        _: Annotated[Caller, Depends(reader)],
        connection: Annotated[Connection, Depends(database)],
    ) -> dict[str, Any]:
        """The decisions recorded for a case, newest first."""
        with connection.cursor(row_factory=dict_row) as cursor:
            found = cursor.execute(
                "SELECT id AS decision_id, outcome, decided_at FROM decisions"
                " WHERE case_id = %s ORDER BY decided_at DESC LIMIT 100",
                [case_id],
            ).fetchall()
        return {"decisions": found}

    @app.post("/v1/context/as-of", status_code=201)
    def past_context(
        body: PastRequest,
        caller: Annotated[Caller, Depends(reader)],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Read context at any past moment. A decision cannot be based on this."""

        def work() -> tuple[int, dict[str, Any]]:
            reading_id, values = read_past(
                connection,
                services.context,
                services.signer,
                caller=caller.name,
                customer_id=body.customer_id,
                happened_before=body.happened_before,
                known_at=body.known_at or body.happened_before,
                features=body.features,
            )
            return 201, {"reading_id": str(reading_id), "features": values}

        request = {"past": body.model_dump(mode="json"), "definition": context_hash}
        status, answer = once(connection, caller.name, key, request, work)
        return JSONResponse(answer, status)

    def operator(caller: Annotated[Caller, Depends(needs("replays:run"))]) -> Caller:
        return reader(caller)

    def start(
        connection: Connection, caller: Caller, key: str, kind: str, body: BaseModel
    ) -> JSONResponse:
        request = body.model_dump(mode="json")

        def work() -> tuple[int, dict[str, Any]]:
            job_id = submit(connection, kind, request, caller.name)
            return 202, {"job_id": str(job_id), "status": "queued"}

        status, answer = once(connection, caller.name, key, {kind: request}, work)
        return JSONResponse(answer, status, headers={"Location": f"/v1/jobs/{answer['job_id']}"})

    @app.post("/v1/impact", status_code=202)
    def start_impact(
        body: ImpactRequest,
        caller: Annotated[Caller, Depends(operator)],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Start finding the decisions that a batch, an ingestion run or one fact affects."""
        return start(connection, caller, key, "impact", body)

    @app.post("/v1/replays", status_code=202)
    def start_replay(
        body: ReplayRequest,
        caller: Annotated[Caller, Depends(operator)],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Start replaying every decision an impact run found."""
        return start(connection, caller, key, "replay", body)

    @app.get("/v1/jobs/{job_id}")
    def job(
        job_id: UUID,
        caller: Annotated[Caller, Depends(operator)],
        connection: Annotated[Connection, Depends(database)],
    ) -> dict[str, Any]:
        """Progress and result of a job this caller started."""
        found = read_job(connection, job_id, caller.name)
        if found is None:
            raise Problem(404, "No such job")
        return found

    @app.get("/v1/reviews")
    def list_reviews(
        _: Annotated[Caller, Depends(needs("reviews:write"))],
        connection: Annotated[Connection, Depends(database)],
    ) -> dict[str, Any]:
        """Decisions a correction would change, waiting for a person."""
        return {"reviews": [asdict(review) for review in open_reviews(connection)]}

    @app.post("/v1/reviews/{review_id}/resolve", status_code=201)
    def resolve_review(
        review_id: UUID,
        body: ResolveRequest,
        caller: Annotated[Caller, Depends(needs("reviews:write"))],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Record what a person decided about a review."""

        def work() -> tuple[int, dict[str, Any]]:
            outcome_id = resolve(
                connection,
                services.signer,
                review_id,
                body.resolution,
                by=f"{body.by} via {caller.name}",
                reason=body.reason,
            )
            return 201, {"outcome_id": str(outcome_id), "resolution": body.resolution}

        request = {"review": str(review_id), **body.model_dump(mode="json")}
        status, answer = once(connection, caller.name, key, request, work)
        return JSONResponse(answer, status)

    def subscriber(caller: Annotated[Caller, Depends(needs("notices:write"))]) -> Caller:
        return reader(caller)

    @app.post("/v1/subscriptions", status_code=201)
    def start_notices(
        body: SubscribeRequest,
        caller: Annotated[Caller, Depends(subscriber)],
        key: Key,
        connection: Annotated[Connection, Depends(database)],
    ) -> JSONResponse:
        """Send signed notices to an address when a decision is questioned or reviewed."""

        def work() -> tuple[int, dict[str, Any]]:
            found = subscribe(connection, caller.name, body.url, services.notice_hosts)
            return 201, {"subscription_id": str(found), "public_key": services.notice_key.public}

        request = {"subscribe": body.model_dump()}
        status, answer = once(connection, caller.name, key, request, work)
        return JSONResponse(answer, status)

    @app.delete("/v1/subscriptions/{subscription_id}", status_code=204)
    def end_notices(
        subscription_id: UUID,
        caller: Annotated[Caller, Depends(subscriber)],
        connection: Annotated[Connection, Depends(database)],
    ) -> None:
        if not unsubscribe(connection, caller.name, subscription_id):
            raise Problem(404, "No such subscription")

    @app.get("/v1/quarantine")
    def held_records(
        _: Annotated[Caller, Depends(needs("quarantine:read"))],
        connection: Annotated[Connection, Depends(database)],
    ) -> dict[str, Any]:
        """Held records and why, without their contents."""
        with connection.cursor(row_factory=dict_row) as cursor:
            held = cursor.execute(
                "SELECT id, source, held_at, failed, detail FROM quarantine"
                " WHERE status = 'held' ORDER BY held_at, id LIMIT 200"
            ).fetchall()
        return {"held": held}

    if services.screen is not None:
        app.mount("/review", StaticFiles(directory=services.screen, html=True), name="review")
    return app


def _fact(fact: Fact) -> dict[str, Any]:
    """Where a fact came from and when, without its contents."""
    return {
        "fact_id": fact.fact_id,
        "kind": fact.kind,
        "source_key": fact.source_key,
        "revision": fact.revision,
        "reason": fact.reason,
        "batch_hash": fact.batch_hash,
        "happened_at": fact.happened_at,
        "learned_at": fact.learned_at,
    }
