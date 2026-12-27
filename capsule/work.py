"""Longer work asked for through the API and done by `capsule worker`."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from capsule.database import Connection

ATTEMPTS = 3
log = logging.getLogger(__name__)

type Handler = Callable[[Connection, Mapping[str, Any]], dict[str, Any]]


class Refused(Exception):
    """The request itself is wrong, so trying again will not help."""


def submit(
    connection: Connection, kind: str, request: Mapping[str, Any], requested_by: str
) -> UUID:
    row = connection.execute(
        "INSERT INTO jobs (kind, request, requested_by) VALUES (%s, %s, %s) RETURNING id",
        [kind, Jsonb(request), requested_by],
    ).fetchone()
    assert row is not None
    job_id: UUID = row[0]
    return job_id


def read_job(connection: Connection, job_id: UUID, requested_by: str) -> dict[str, Any] | None:
    """A job's progress, for the caller who asked for it."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            "SELECT id, kind, status, result, created_at, finished_at FROM jobs"
            " WHERE id = %s AND requested_by = %s",
            [job_id, requested_by],
        ).fetchone()


@dataclass(frozen=True)
class Worker:
    database: str
    handlers: Mapping[str, Handler]

    def do_one(self) -> bool:
        """Do the oldest waiting job. Returns False if there was none.

        One connection holds the job while another does the work, so a crash frees the job at once
        and the work's own commits hold no locks that would keep bank records waiting.
        """
        with (
            psycopg.connect(self.database) as claim,
            psycopg.connect(self.database, autocommit=True) as connection,
        ):
            job = claim.execute(
                "SELECT id, kind, request, attempts FROM jobs"
                " WHERE status = 'queued' AND kind = ANY(%s)"
                " ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED",
                [list(self.handlers)],
            ).fetchone()
            if job is None:
                return False
            job_id, kind, request, attempts = job
            status = "done"
            try:
                result = self.handlers[kind](connection, request)
            except Refused as error:
                status, result = "failed", {"error": str(error)}
            except Exception:
                log.exception("job %s failed", job_id)
                status = "queued" if attempts + 1 < ATTEMPTS else "failed"
                result = {"error": "the job failed, and the worker's log says why"}
            claim.execute(
                "UPDATE jobs SET status = %s, result = %s, attempts = attempts + 1,"
                " finished_at = CASE WHEN %s <> 'queued' THEN clock_timestamp() END WHERE id = %s",
                [status, Jsonb(result), status, job_id],
            )
        return True


def handlers(
    open_model: Callable[[], Any], verifier: Any, embedder: Any = None
) -> dict[str, Handler]:
    """The kinds of job there are."""
    from capsule.impact import UnknownChange, of_facts, positions_of
    from capsule.replay import NoSuchRun, replay_impact

    def impact(connection: Connection, request: Mapping[str, Any]) -> dict[str, Any]:
        try:
            found = of_facts(connection, positions_of(connection, request["change"]))
        except UnknownChange as error:
            raise Refused(f"no facts from {request['change']}") from error
        return {
            "impact_run_id": str(found.run_id),
            "considered": found.considered,
            "affected": [str(decision) for decision in found.decisions],
        }

    def replay(connection: Connection, request: Mapping[str, Any]) -> dict[str, Any]:
        try:
            done = replay_impact(
                connection,
                UUID(request["impact_run_id"]),
                open_model(),
                verifier,
                embedder=embedder,
            )
        except NoSuchRun as error:
            raise Refused(f"no impact run {error}") from error
        groups: dict[str, list[str]] = {"same": [], "changed": [], "inconclusive": []}
        for one in done:
            groups[one.result].append(str(one.decision_id))
        return dict(groups)

    return {"impact": impact, "replay": replay}
