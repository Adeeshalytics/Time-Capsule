"""Numbers for Prometheus: what the store holds, and how the API is doing."""

import logging
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import psycopg
from prometheus_client import CollectorRegistry, Counter, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

log = logging.getLogger(__name__)

REQUESTS = Histogram(
    "capsule_request_seconds",
    "Time to answer API requests",
    ["method", "route", "status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
SERVED = Counter("capsule_facts_served_total", "Facts given to agents", ["feature", "status"])


@dataclass(frozen=True)
class Gauge:
    name: str
    help: str
    labels: tuple[str, ...]
    query: str
    """Gives the labels, then the value."""


GAUGES = [
    Gauge(
        "capsule_learned_delay_seconds",
        "How long after it happened a fact was learned, 95th percentile of the last day",
        ("source",),
        "SELECT kind, percentile_cont(0.95) WITHIN GROUP"
        " (ORDER BY extract(epoch FROM learned_at - happened_at)) FROM facts"
        " WHERE learned_at > clock_timestamp() - interval '1 day' GROUP BY kind",
    ),
    Gauge(
        "capsule_quarantine_held",
        "Records held for a person to look at",
        ("source",),
        "SELECT source, count(*) FILTER (WHERE status = 'held') FROM quarantine GROUP BY source",
    ),
    Gauge(
        "capsule_feature_age_seconds",
        "Time since each feature was last calculated for any customer",
        ("feature",),
        "SELECT d.feature, extract(epoch FROM clock_timestamp() - v.happened_before)"
        " FROM (SELECT DISTINCT name AS feature FROM feature_definitions) d CROSS JOIN LATERAL"
        " (SELECT happened_before FROM feature_values WHERE feature = d.feature"
        " ORDER BY happened_before DESC LIMIT 1) v",
    ),
    Gauge(
        "capsule_verification_problems",
        "Changed or missing records found by the last verification",
        (),
        "SELECT problems FROM verifications ORDER BY id DESC LIMIT 1",
    ),
    Gauge(
        "capsule_verification_age_seconds",
        "Time since the last verification",
        (),
        "SELECT extract(epoch FROM clock_timestamp() - checked_at)"
        " FROM verifications ORDER BY id DESC LIMIT 1",
    ),
    Gauge(
        "capsule_job_seconds",
        "Average time from asking to finishing for jobs of the last hour",
        ("kind", "status"),
        "SELECT kind, status, avg(extract(epoch FROM finished_at - created_at)) FROM jobs"
        " WHERE finished_at > clock_timestamp() - interval '1 hour' GROUP BY kind, status",
    ),
    Gauge(
        "capsule_jobs_waiting",
        "Jobs that have not finished",
        (),
        "SELECT count(*) FROM jobs WHERE status = 'queued'",
    ),
    Gauge(
        "capsule_reviews_open",
        "Decisions waiting for a person",
        (),
        "SELECT count(*) FROM reviews r"
        " WHERE NOT EXISTS (SELECT 1 FROM review_outcomes o WHERE o.review_id = r.id)",
    ),
    Gauge(
        "capsule_notices",
        "Recall notices waiting to be sent, or given up on",
        ("status",),
        "SELECT s.status, count(n.id) FROM unnest(ARRAY['waiting', 'dead']) s (status)"
        " LEFT JOIN notices n ON n.status = s.status GROUP BY s.status",
    ),
    Gauge(
        "capsule_ledger_entries",
        "Signed entries in the chain",
        (),
        "SELECT coalesce(max(number), 0) FROM ledger",
    ),
]


@dataclass(frozen=True)
class StoreCollector(Collector):
    """Asks the database each time Prometheus calls."""

    database: str

    def describe(self) -> Iterable[Metric]:
        # Given up front, so registering does not need the database.
        return [GaugeMetricFamily(g.name, g.help, labels=g.labels) for g in GAUGES]

    def collect(self) -> Iterator[Metric]:
        up = GaugeMetricFamily("capsule_store_up", "Whether the database could be read")
        try:
            found = self._read()
        except psycopg.Error as error:
            log.warning("could not read the store: %s", error)
            up.add_metric([], 0)
            yield up
            return
        up.add_metric([], 1)
        yield up
        yield from found

    def _read(self) -> list[Metric]:
        found: list[Metric] = []
        with psycopg.connect(self.database, connect_timeout=5) as connection:
            connection.read_only = True
            connection.execute("SET LOCAL statement_timeout = '8s'")
            for gauge in GAUGES:
                family = GaugeMetricFamily(gauge.name, gauge.help, labels=gauge.labels)
                for *labels, value in connection.execute(gauge.query.encode()):
                    if value is not None:
                        family.add_metric(labels, float(value))
                found.append(family)
        return found


def serve_store_metrics(database: str, port: int, stop: threading.Event) -> None:
    registry = CollectorRegistry()
    registry.register(StoreCollector(database))
    server, _ = start_http_server(port, registry=registry)
    stop.wait()
    server.shutdown()
