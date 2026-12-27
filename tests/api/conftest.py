from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from capsule.api.app import Services, create_app
from capsule.api.limits import MemoryLimiter
from capsule.database import Connection, app_url
from capsule.features import refresh
from capsule.receipts import StoredValues
from capsule.signing import Signer
from tests.api.helpers import TOKENS
from tests.features.helpers import CONTEXT
from tests.history.helpers import add, fact


@pytest.fixture
def services(fresh_url: str, signer: Signer) -> Services:
    return Services(
        pool=ConnectionPool(app_url(fresh_url), min_size=1, max_size=8, timeout=2, open=False),
        context=CONTEXT,
        values=StoredValues(),
        signer=signer,
        tokens=TOKENS,
        limiter=MemoryLimiter(1000),
    )


@pytest.fixture
def client(services: Services, connection: Connection, signer: Signer) -> Iterator[TestClient]:
    now = datetime.now(UTC)
    payment = {"amount_lkr": "500.00", "country": "LK"}
    add(connection, signer, fact("t1", happened_at=now - timedelta(minutes=5), value=payment))
    refresh(connection, CONTEXT)
    with TestClient(create_app(services), raise_server_exceptions=False) as client:
        yield client
