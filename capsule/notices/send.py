"""Delivering notices, with growing delays after a failure."""

import logging
import random
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import psycopg

from capsule.canonical import canonical
from capsule.notices.queue import AddressRefused, check_address
from capsule.notices.signature import NoticeKey

# About nine hours in all, so a receiver can be down overnight.
DELAYS = [
    timedelta(seconds=10),
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
]
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Courier:
    database: str
    key: NoticeKey
    http: httpx.Client
    """Must not follow redirects, which could lead to a host that is not allowed."""
    hosts: Collection[str]

    def send_one(self) -> bool:
        """Send the notice that has waited longest. Returns False if none is due."""
        with psycopg.connect(self.database) as connection:
            row = connection.execute(
                "SELECT n.id, n.body, n.attempts, s.url, s.ended_at IS NOT NULL"
                " FROM notices n JOIN subscriptions s ON s.id = n.subscription_id"
                " WHERE n.status = 'waiting' AND n.next_attempt_at <= clock_timestamp()"
                " ORDER BY n.next_attempt_at LIMIT 1 FOR UPDATE OF n SKIP LOCKED"
            ).fetchone()
            if row is None:
                return False
            notice_id, body, attempts, url, ended = row
            if ended:
                connection.execute("UPDATE notices SET status = 'ended' WHERE id = %s", [notice_id])
                return True
            problem = self._send(str(notice_id), canonical(body), url)
            if problem is None:
                connection.execute(
                    "UPDATE notices SET status = 'delivered', attempts = attempts + 1,"
                    " last_error = NULL, delivered_at = clock_timestamp() WHERE id = %s",
                    [notice_id],
                )
                return True
            last = attempts >= len(DELAYS)
            # Spread out, so receivers that failed together are not all called together again.
            delay = timedelta(0) if last else DELAYS[attempts] * random.uniform(1, 1.2)
            log.warning("notice %s failed: %s", notice_id, problem)
            connection.execute(
                "UPDATE notices SET status = %s, attempts = attempts + 1, last_error = %s,"
                " next_attempt_at = clock_timestamp() + %s WHERE id = %s",
                ["dead" if last else "waiting", problem, delay, notice_id],
            )
        return True

    def _send(self, notice_id: str, body: bytes, url: str) -> str | None:
        """What went wrong, or None."""
        headers = self.key.headers(notice_id, datetime.now(UTC), body)
        try:
            check_address(url, self.hosts)
            with self.http.stream(
                "POST", url, content=body, headers=headers | {"Content-Type": "application/json"}
            ) as response:
                # The answer's text is never read, since it could be endless or hold anything.
                return None if response.is_success else f"answered {response.status_code}"
        except AddressRefused as error:
            return str(error)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            return type(error).__name__
