"""One exact byte form for each record, so equal records always have equal hashes."""

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID


def canonical(value: object) -> bytes:
    return json.dumps(
        _plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _plain(value: object) -> object:
    match value:
        case None | bool() | int() | str():
            return value
        case UUID():
            return str(value)
        case datetime():
            if value.tzinfo is None:
                raise ValueError("a timestamp needs a time zone")
            return value.astimezone(UTC).isoformat(timespec="microseconds")
        case Mapping():
            if not all(isinstance(key, str) for key in value):
                raise TypeError("keys must be text")
            return {key: _plain(item) for key, item in value.items()}
        case Sequence() if not isinstance(value, bytes | bytearray):
            return [_plain(item) for item in value]
    # Floats land here on purpose: they do not survive every store unchanged.
    raise TypeError(f"{type(value).__name__} has no exact form; use text for decimals")
