"""Turning raw bank messages into records the store can safely keep."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from capsule.history import NewFact
from capsule.quality.checks import Check

COMMON = frozenset({"customer_id", "revision", "withdrawn"})


@dataclass(frozen=True)
class Source:
    name: str
    topic: str
    key: str
    event_time: str
    columns: frozenset[str]
    personal: frozenset[str] = frozenset()
    checks: tuple[Check, ...] = ()
    max_bad_rows: Decimal = Decimal("0.02")

    @property
    def allowed(self) -> frozenset[str]:
        return self.columns | COMMON | {self.key, self.event_time}


@dataclass(frozen=True)
class Message:
    data: bytes
    origin: str
    """Where it was read from, unique and the same on every delivery."""


class Unreadable(ValueError):
    """The message cannot be encrypted field by field, so it must not reach the archive."""


class Malformed(ValueError):
    """The record is readable but cannot become a fact."""


def parse(source: Source, data: bytes) -> dict[str, Any]:
    try:
        record = json.loads(data, parse_float=_refuse, parse_constant=_refuse)
    except Unreadable:
        raise
    except (ValueError, RecursionError) as error:
        raise Unreadable("not valid JSON") from error
    if not isinstance(record, dict):
        raise Unreadable("not a JSON object")
    if not isinstance(record.get("customer_id"), str) or not record["customer_id"]:
        raise Unreadable("no customer_id")
    unknown = record.keys() - source.allowed
    if unknown:
        raise Unreadable(f"{len(unknown)} undefined field(s)")
    if any(isinstance(value, dict | list) for value in record.values()):
        raise Unreadable("nested values are not supported")
    if any(isinstance(value, str) and not _storable(value) for value in record.values()):
        raise Unreadable("text that cannot be stored")
    return record


def to_fact(source: Source, record: Mapping[str, Any]) -> NewFact:
    key, revision = record.get(source.key), record.get("revision", 1)
    withdrawn = record.get("withdrawn", False)
    if not isinstance(key, str) or not key:
        raise Malformed(f"{source.key} is missing")
    if type(revision) is not int or not 1 <= revision < 2**31:
        raise Malformed("revision must be a whole number from 1")
    if type(withdrawn) is not bool:
        raise Malformed("withdrawn must be true or false")
    identity = COMMON | {source.key, source.event_time}
    return NewFact(
        kind=source.name,
        source_key=key,
        revision=revision,
        customer_id=record["customer_id"],
        happened_at=_moment(source.event_time, record.get(source.event_time)),
        value={name: value for name, value in record.items() if name not in identity},
        withdrawn=withdrawn,
    )


def _moment(name: str, value: object) -> datetime:
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise Malformed(f"{name} must be a time with a time zone")
    return moment


def _storable(text: str) -> bool:
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return "\x00" not in text


def _refuse(literal: str) -> object:
    raise Unreadable("decimals must be sent as text")
