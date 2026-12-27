from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from capsule.definitions import Context, load
from capsule.quality import Check
from tests.definitions.helpers import FRAUD, definition


def test_the_fraud_context() -> None:
    context = load(FRAUD)
    assert context.features["txn_count_24h"].window == timedelta(hours=24)
    assert context.features_for("fraud-agent") == context.features.keys()
    assert context.features_for("auditor") == frozenset()
    assert context.features_for("stranger") == frozenset()
    transactions = next(s for s in context.ingest_sources() if s.name == "transactions")
    assert transactions.max_bad_rows == Decimal("0.02")
    assert transactions.checks[0] == Check("amount", "greater_than", 0)
    assert Check("amount_lkr", "number") in transactions.checks
    customers = next(s for s in context.ingest_sources() if s.name == "customers")
    assert customers.personal == {"name", "phone", "account_number"}


def change(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def apply(whole: dict[str, Any]) -> None:
        *parents, last = path.split("/")
        target = whole
        for name in parents:
            target = target[name]
        target[last] = value

    return apply


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("apiVersion", "context/v2", "context/v1"),
        ("surprise", 1, "Extra inputs"),
        ("version", "1.0", "pattern"),
        ("features/new_device/window", "24", "write a duration"),
        ("features/new_device/window", "0h", "write a duration"),
        ("features/new_device/column", None, "first_seen_within needs a column"),
        ("features/new_device/column", "nothing", "unknown column nothing"),
        ("features/new_device/from", "nothing", "unknown source nothing"),
        ("features/txn_count_24h/column", "amount", "count needs no column"),
        ("features/avg_amount_30d/column", "currency", "avg needs a decimal column"),
        ("features/Bad'; DROP", {}, "lower-case letters"),
        ("sources/devices/topic", "bank.transactions", "share a topic"),
        ("sources/devices/key", "customer_id", "columns of their own"),
        ("sources/devices/columns", {"revision": "text", "device_id": "text"}, "already built in"),
        ("sources/devices/checks", [{"column": "x", "rule": "present"}], "unknown column x"),
        ("sources/devices/checks", [{"column": "device_id", "rule": "in"}], "needs values"),
        ("sources/customers/checks", [{"column": "name", "rule": "present"}], "is encrypted"),
        ("sources/transactions/max_bad_rows", 2, "write a share"),
        ("sources/transactions/max_bad_rows", "200%", "less than or equal to 1"),
        ("access/fraud-agent/features", ["nothing"], "unknown feature nothing"),
        ("access/fraud-agent/documents", ["nothing"], "unknown documents nothing"),
        ("personal_data", ["passport"], "no source has a column passport"),
        ("personal_data", ["country"], "country is personal data"),
    ],
)
def test_mistakes_are_explained(path: str, value: Any, message: str) -> None:
    whole = definition()
    change(path, value)(whole)
    with pytest.raises(ValidationError, match=message):
        Context.model_validate(whole)


def test_a_repeated_key_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "twice.yaml"
    path.write_text("features:\n  a: 1\n  a: 2\n")
    with pytest.raises(ValueError, match="a is defined twice"):
        load(path)
