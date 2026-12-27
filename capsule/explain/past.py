from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

from capsule.database import Connection
from capsule.definitions import Context
from capsule.features import recalculate, register
from capsule.history import position_at
from capsule.receipts import UnknownFeature
from capsule.receipts.ledger import add_entry, text
from capsule.signing import Signer


def read_past(
    connection: Connection,
    context: Context,
    signer: Signer,
    *,
    caller: str,
    customer_id: str,
    happened_before: datetime,
    known_at: datetime,
    features: Collection[str] | None = None,
) -> tuple[UUID, dict[str, str | None]]:
    """Read context at any past moment, leaving a signed record of who read what."""
    asked = set(context.features if features is None else features)
    if unknown := asked - context.features.keys():
        raise UnknownFeature(", ".join(sorted(unknown)))
    with connection.transaction():
        hashes = register(connection, context)
        known_up_to = position_at(connection, known_at)
        values = {
            name: recalculate(
                connection, hashes[name], customer_id, happened_before, known_up_to
            ).value
            for name in sorted(asked)
        }

        def make_body(_: UUID, now: datetime) -> dict[str, Any]:
            return {
                "caller": caller,
                "customer_id": customer_id,
                "happened_before": text(happened_before),
                "known_up_to": known_up_to,
                "features": [
                    {"name": name, "value": value, "definition_hash": hashes[name]}
                    for name, value in values.items()
                ],
                "read_at": text(now),
            }

        reading_id, _ = add_entry(connection, "past_reading", make_body, signer)
    return reading_id, values
