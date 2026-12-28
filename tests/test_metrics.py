import re
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, generate_latest

from capsule.database import Connection, allow_login, app_url
from capsule.metrics import GAUGES, REQUESTS, SERVED, StoreCollector
from tests.api.conftest import client, services  # noqa: F401
from tests.api.helpers import ask, headers

pytestmark = pytest.mark.database


def scrape(url: str) -> dict[str, float]:
    registry = CollectorRegistry()
    registry.register(StoreCollector(url))
    lines = generate_latest(registry).decode().splitlines()
    return {name: float(value) for name, value in (n.rsplit(" ", 1) for n in lines if n[0] != "#")}


def test_the_store_is_measured(
    client: TestClient,  # noqa: F811
    connection: Connection,
    fresh_url: str,
) -> None:
    connection.execute("INSERT INTO verifications (problems) VALUES (2), (0)")
    found = scrape(app_url(fresh_url))
    assert found["capsule_store_up"] == 1
    assert 290 < found['capsule_learned_delay_seconds{source="transactions"}'] < 360
    assert found["capsule_verification_problems"] == 0
    assert found["capsule_reviews_open"] == 0
    assert found['capsule_notices{status="dead"}'] == 0
    assert found['capsule_feature_age_seconds{feature="new_device"}'] < 120


def test_an_unreachable_store_is_reported() -> None:
    assert scrape("postgresql://x:x@127.0.0.1:1/x") == {"capsule_store_up": 0.0}


def test_requests_are_counted_by_route_without_ids(client: TestClient) -> None:  # noqa: F811
    ask(client)
    client.get("/v1/cases/secret-case/decisions", headers=headers("auditor"))
    client.get("/v1/nothing/secret-case")
    text = generate_latest().decode()
    assert "/v1/cases/{case_id}/decisions" in text
    assert "secret-case" not in text
    assert SERVED.labels("txn_count_24h", "served")._value.get() >= 1


def test_every_alert_and_chart_uses_a_real_metric() -> None:
    known = {gauge.name for gauge in GAUGES} | {"capsule_store_up", "capsule_facts_served_total"}
    known |= {f"capsule_request_seconds_{part}" for part in ("bucket", "count", "sum")}
    for path in [*Path("deploy/monitoring").glob("*.json"), Path("deploy/monitoring/alerts.yaml")]:
        used = set(re.findall(r"\bcapsule_\w+", path.read_text("utf-8")))
        assert used and used <= known, path
    assert REQUESTS._name == "capsule_request_seconds"


def test_the_applications_login_cannot_change_history(
    connection: Connection, fresh_url: str
) -> None:
    url = psycopg.conninfo.make_conninfo(fresh_url, user="capsule_login_test", password="it's")
    try:
        allow_login(connection, url)
        allow_login(connection, url)
        with psycopg.connect(url, autocommit=True) as login:
            login.execute("SELECT count(*) FROM facts")
            for change in ("DELETE FROM facts", "SET ROLE capsule", "CREATE TABLE x (y int)"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    login.execute(change.encode())
    finally:
        connection.execute("DROP ROLE IF EXISTS capsule_login_test")
    with pytest.raises(ValueError, match="administrator"):
        allow_login(connection, fresh_url)
