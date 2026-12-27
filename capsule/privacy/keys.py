"""Personal fields, encrypted with one key per customer. Destroying the key erases them."""

import base64
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from capsule.canonical import canonical
from capsule.database import Connection

MARKER = "encrypted"
VERSION = "v1"


class CustomerErased(Exception):
    """The customer's key was destroyed, so their personal data cannot be read or added."""


def is_encrypted(value: object) -> bool:
    return isinstance(value, Mapping) and set(value) == {MARKER}


@dataclass(frozen=True)
class Vault:
    """Wraps customer keys with a master key that stays outside the database."""

    master_key: bytes

    @staticmethod
    def new_master_key() -> bytes:
        return AESSIV.generate_key(512)

    def encrypt(
        self,
        connection: Connection,
        customer_id: str,
        record: Mapping[str, Any],
        personal: Collection[str],
    ) -> dict[str, Any]:
        """Replace personal fields with encrypted ones.

        Equal values for one customer and field encrypt equally, so a repeated event is still
        recognised as a repeat.
        """
        fields = [f for f in record if f in personal and record[f] is not None]
        if not fields:
            return dict(record)
        key = AESSIV(self._key(connection, customer_id, create=True))
        hidden = {
            field: {MARKER: _pack(key.encrypt(canonical(record[field]), _bind(customer_id, field)))}
            for field in fields
        }
        return {**record, **hidden}

    def decrypt(
        self, connection: Connection, customer_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        fields = [f for f, value in record.items() if is_encrypted(value)]
        if not fields:
            return dict(record)
        key = AESSIV(self._key(connection, customer_id, create=False))
        shown = {
            field: json.loads(
                key.decrypt(_unpack(record[field][MARKER]), _bind(customer_id, field))
            )
            for field in fields
        }
        return {**record, **shown}

    def erase(self, connection: Connection, customer_id: str) -> bool:
        """Destroy the customer's key. Returns False if it was already destroyed."""
        cursor = connection.execute(
            """
            INSERT INTO customer_keys (customer_id, destroyed_at) VALUES (%s, clock_timestamp())
            ON CONFLICT (customer_id) DO UPDATE
                SET wrapped_key = NULL, destroyed_at = clock_timestamp()
                WHERE customer_keys.destroyed_at IS NULL
            """,
            [customer_id],
        )
        return cursor.rowcount == 1

    def _key(self, connection: Connection, customer_id: str, *, create: bool) -> bytes:
        wrapper, bound = AESSIV(self.master_key), _bind(customer_id, "key")
        if create:
            fresh = wrapper.encrypt(AESSIV.generate_key(512), bound)
            connection.execute(
                "INSERT INTO customer_keys (customer_id, wrapped_key) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                [customer_id, fresh],
            )
        # The shared lock makes an erasure wait until data using this key is committed.
        row = connection.execute(
            "SELECT wrapped_key FROM customer_keys WHERE customer_id = %s FOR SHARE", [customer_id]
        ).fetchone()
        if row is None:
            raise KeyError(customer_id)
        if row[0] is None:
            raise CustomerErased(customer_id)
        return wrapper.decrypt(bytes(row[0]), bound)


def _bind(customer_id: str, field: str) -> list[bytes]:
    return [VERSION.encode(), customer_id.encode(), field.encode()]


def _pack(data: bytes) -> str:
    return f"{VERSION}:{base64.b64encode(data).decode()}"


def _unpack(text: str) -> bytes:
    version, _, data = text.partition(":")
    if version != VERSION:
        raise ValueError(f"unknown encryption version {version!r}")
    return base64.b64decode(data, validate=True)
