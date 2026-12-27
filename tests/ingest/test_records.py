import json
from typing import Any

import pytest

from capsule.ingest.records import Malformed, Unreadable, parse, to_fact
from tests.ingest.helpers import CUSTOMERS, customer


def raw(**changes: Any) -> bytes:
    return json.dumps(customer(**changes)).encode()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"{",
        b"\xff\xfe",
        b"[]",
        b"null",
        b"[" * 100_000,
        b'{"customer_id": 7}',
        b'{"customer_id": "c1", "balance": 1.5}',
        b'{"customer_id": "c1", "balance": NaN}',
        raw(full_name="Nimali Perera"),
        raw(name={"first": "Nimali"}),
        raw(segment="a\x00b"),
        b'{"customer_id": "c1", "segment": "\\ud800"}',
    ],
)
def test_unreadable_messages(data: bytes) -> None:
    with pytest.raises(Unreadable) as error:
        parse(CUSTOMERS, data)
    assert "Nimali" not in str(error.value) and "full_name" not in str(error.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"profile_id": None},
        {"profile_id": ""},
        {"revision": 0},
        {"revision": True},
        {"revision": "2"},
        {"revision": 2**31},
        {"withdrawn": "yes"},
        {"updated_at": None},
        {"updated_at": "yesterday"},
        {"updated_at": "2026-12-01T10:00:00"},
    ],
)
def test_malformed_records(changes: dict[str, Any]) -> None:
    with pytest.raises(Malformed):
        to_fact(CUSTOMERS, parse(CUSTOMERS, raw(**changes)))


def test_a_good_record_becomes_a_fact() -> None:
    fact = to_fact(CUSTOMERS, parse(CUSTOMERS, raw(revision=2)))
    assert (fact.kind, fact.source_key, fact.revision) == ("customers", "p1", 2)
    assert fact.value == {"name": "Nimali Perera", "phone": "+94770000000", "segment": "retail"}
