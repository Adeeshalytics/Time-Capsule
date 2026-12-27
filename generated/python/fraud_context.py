# Generated from fraud-context 1.2.0. Do not edit.
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Self

CONTEXT_NAME = "fraud-context"
CONTEXT_HASH = "c024cdb822eb9f89b2c92cc35e4aa421c437637e11c542c38d3c293a11acdc85"


@dataclass(frozen=True)
class FraudContext:
    """Facts for one customer. None means missing or too old, never zero."""

    avg_amount_30d: Decimal | None
    """Average amount_lkr of transactions in the last 30d."""
    countries_7d: int | None
    """Number of different country values in transactions in the last 7d."""
    new_device: bool | None
    """Whether any device_id in devices was first seen in the last 1d."""
    txn_count_24h: int | None
    """Number of transactions in the last 1d."""

    @classmethod
    def from_features(cls, values: Mapping[str, Any]) -> Self:
        return cls(
            avg_amount_30d=None if values.get("avg_amount_30d") is None else Decimal(values["avg_amount_30d"]),
            countries_7d=values.get("countries_7d"),
            new_device=values.get("new_device"),
            txn_count_24h=values.get("txn_count_24h"),
        )
