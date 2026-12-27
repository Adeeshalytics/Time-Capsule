"""Every error has the same shape (RFC 9457) and carries a trace ID."""

import logging
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import psycopg
import redis
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException

from capsule.explain import NoSuchDecision
from capsule.notices import AddressRefused
from capsule.receipts import DecisionRefused, Unexplained, UnknownFeature
from capsule.replay.reviews import AlreadyResolved, NoSuchReview

LARGEST_BODY = 64 * 1024
log = logging.getLogger(__name__)


class Problem(Exception):
    def __init__(self, status: int, title: str, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(title)
        self.status, self.title, self.headers = status, title, dict(headers or {})


def trace_id(request: Request) -> str:
    """The caller's W3C trace, or a new one."""
    parts = request.headers.get("traceparent", "").split("-")
    if len(parts) == 4 and len(parts[1]) == 32 and parts[1].isalnum():
        return parts[1]
    if not hasattr(request.state, "trace_id"):
        request.state.trace_id = uuid4().hex
    return str(request.state.trace_id)


def problem_response(
    request: Request,
    status: int,
    title: str,
    headers: Mapping[str, str] | None = None,
    **more: Any,
) -> JSONResponse:
    body = {
        "type": "about:blank",
        "title": title,
        "status": status,
        "trace_id": trace_id(request),
    }
    return JSONResponse(body | more, status, headers=headers, media_type="application/problem+json")


def refuse_size(request: Request) -> JSONResponse | None:
    """The answer to a body that is too large, or whose size is not stated."""
    if request.method != "POST":
        return None
    size = request.headers.get("content-length", "")
    if not size.isascii() or not size.isdigit():
        return problem_response(request, 411, "Send a Content-Length")
    if int(size) > LARGEST_BODY:
        return problem_response(request, 413, "The request is too large")
    return None


def add_error_handlers(app: FastAPI) -> None:
    answer = problem_response

    @app.exception_handler(Problem)
    def problem(request: Request, error: Problem) -> JSONResponse:
        return answer(request, error.status, error.title, error.headers)

    @app.exception_handler(HTTPException)
    def http(request: Request, error: HTTPException) -> JSONResponse:
        return answer(request, error.status_code, str(error.detail), error.headers)

    @app.exception_handler(RequestValidationError)
    def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # The rejected input is left out, since it could hold personal data.
        errors = [
            {"where": ".".join(map(str, e["loc"])), "problem": e["msg"]} for e in error.errors()
        ]
        return answer(request, 422, "The request is not valid", errors=errors)

    @app.exception_handler(AddressRefused)
    def address(request: Request, error: AddressRefused) -> JSONResponse:
        return answer(request, 422, f"This address cannot be used: {error}")

    @app.exception_handler(UnknownFeature)
    def unknown(request: Request, error: UnknownFeature) -> JSONResponse:
        return answer(request, 422, f"Unknown feature: {error}")

    @app.exception_handler(NoSuchDecision)
    def no_decision(request: Request, error: NoSuchDecision) -> JSONResponse:
        return answer(request, 404, "No such decision")

    @app.exception_handler(NoSuchReview)
    def no_review(request: Request, error: NoSuchReview) -> JSONResponse:
        return answer(request, 404, "No such review")

    @app.exception_handler(AlreadyResolved)
    def resolved(request: Request, error: AlreadyResolved) -> JSONResponse:
        return answer(request, 409, "This review was already resolved")

    @app.exception_handler(DecisionRefused)
    def refused(request: Request, error: DecisionRefused) -> JSONResponse:
        return answer(request, 409, f"Decision refused: {error}")

    @app.exception_handler(Unexplained)
    def unexplained(request: Request, error: Unexplained) -> JSONResponse:
        log.error("unexplained online value for %s, trace %s", error, trace_id(request))
        return answer(request, 503, "The online values cannot be explained, so none were served")

    @app.exception_handler(psycopg.errors.InvalidParameterValue)
    def future(request: Request, _: Exception) -> JSONResponse:
        return answer(request, 422, "That moment is in the future")

    @app.exception_handler(psycopg.Error)
    @app.exception_handler(PoolTimeout)
    def database(request: Request, error: Exception) -> JSONResponse:
        log.error("database failure, trace %s", trace_id(request), exc_info=error)
        return answer(request, 503, "Nothing was served, because a receipt could not be saved")

    @app.exception_handler(redis.RedisError)
    def limits(request: Request, error: redis.RedisError) -> JSONResponse:
        log.error("rate limiter failure, trace %s", trace_id(request), exc_info=error)
        return answer(request, 503, "Rate limits cannot be checked right now")

    @app.exception_handler(Exception)
    def anything(request: Request, error: Exception) -> JSONResponse:
        log.error("unexpected failure, trace %s", trace_id(request), exc_info=error)
        return answer(request, 500, "Something went wrong")
