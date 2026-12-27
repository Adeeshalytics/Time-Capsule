"""Checking that every receipt is unchanged, and that every value on it can be explained."""

import hashlib
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.rows import class_row, dict_row

from capsule.canonical import digest
from capsule.database import Connection
from capsule.features import FeatureValue, rebuild
from capsule.receipts.ledger import PURPOSE, START, hash_entry, text
from capsule.signing import Verifier


def verify_ledger(connection: Connection, verifier: Verifier) -> list[str]:
    """Describe everything wrong with receipts and decisions. An empty list means all is well."""
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return [
            *_chain(connection, verifier),
            *_search_tables(connection),
            *_definitions(connection),
            *_values(connection),
            *_passages(connection),
        ]


def _entries(connection: Connection, kind: str | None = None) -> Iterator[dict[str, Any]]:
    with connection.cursor(name="ledger_entries", row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT * FROM ledger WHERE %(kind)s::text IS NULL OR kind = %(kind)s ORDER BY number",
            {"kind": kind},
        )
        yield from cursor


def _chain(connection: Connection, verifier: Verifier) -> Iterator[str]:
    number, previous_hash = 1, START
    for row in _entries(connection):
        name = f"{row['kind']} {row['id']}"
        if row["number"] != number:
            yield f"{name}: expected entry {number}, found {row['number']}"
        if row["previous_hash"] != previous_hash:
            yield f"{name}: does not follow the entry before it"
        content = hash_entry(
            row["number"], row["id"], row["kind"], row["body"], row["previous_hash"]
        )
        if content != row["hash"]:
            yield f"{name}: was changed after it was signed"
        if not verifier.accepts(row["key_id"], PURPOSE, row["hash"], bytes(row["signature"])):
            yield f"{name}: the signature is not valid"
        number, previous_hash = row["number"] + 1, row["hash"]


def _search_tables(connection: Connection) -> Iterator[str]:
    """The tables used for searching must say exactly what the signed records say."""
    signed: dict[str, set[tuple[Any, ...]]] = {
        "receipts": set(),
        "receipt_items": set(),
        "receipt_passages": set(),
        "decisions": set(),
        "decision_receipts": set(),
        "review_outcomes": set(),
    }
    for row in _entries(connection, "receipt"):
        body = row["body"]
        fields = ("case_id", "step", "customer_id", "caller", "context_hash", "served_at")
        signed["receipts"].add((str(row["id"]), *(body[f] for f in fields)))
        for passage in body.get("passages", []):
            signed["receipt_passages"].add((str(row["id"]), passage["passage_id"]))
        for item in body["features"]:
            signed["receipt_items"].add(
                (
                    str(row["id"]),
                    item["name"],
                    item["status"],
                    item["value_id"],
                    item["definition_hash"],
                )
            )
    for row in _entries(connection, "decision"):
        body = row["body"]
        copied = ("case_id", "customer_id", "caller", "outcome", "decided_at")
        signed["decisions"].add((str(row["id"]), *(body[f] for f in copied)))
        signed["decision_receipts"] |= {(str(row["id"]), r) for r in body["receipt_ids"]}
    for row in _entries(connection, "review"):
        body = row["body"]
        kept = ("review_id", "resolution", "resolved_by", "resolved_at")
        signed["review_outcomes"].add((str(row["id"]), *(body[f] for f in kept)))
    for table, expected in signed.items():
        rows = connection.execute(f"SELECT * FROM {table}".encode()).fetchall()
        found = {tuple(map(_plain, row)) for row in rows}
        for entry in sorted({str(row[0]) for row in expected ^ found}):
            yield f"{table} for {entry}: does not match the signed record"


def _plain(value: object) -> object:
    if isinstance(value, datetime):
        return text(value)
    return str(value) if isinstance(value, UUID) else value


def _definitions(connection: Connection) -> Iterator[str]:
    """A changed query could rebuild a wrong value, so queries are checked before they are used."""
    rows = connection.execute("SELECT hash, name, definition, query FROM feature_definitions")
    for stored_hash, name, definition, query in rows.fetchall():
        meaning = {k: v for k, v in definition.items() if k != "max_age"}
        if digest({"name": name, "feature": meaning, "sql": query}) != stored_hash:
            yield f"definition {name} {stored_hash[:12]}: was changed"


def _values(connection: Connection) -> Iterator[str]:
    """Rebuild each value at its own cut-offs. Later cut-offs would raise false alarms."""
    known: dict[str, str | None] = {}
    for row in _entries(connection, "receipt"):
        for item in row["body"]["features"]:
            value_id = item["value_id"]
            if value_id is None:
                continue
            stored = _stored(connection, value_id)
            if stored is None or not _agrees(item, row["body"]["customer_id"], stored):
                yield f"receipt {row['id']}: {item['name']} is not the value that was calculated"
                continue
            if value_id not in known:
                known[value_id] = _rebuilt_wrong(connection, stored)
            if problem := known[value_id]:
                yield f"receipt {row['id']}: {item['name']} {problem}"


def _passages(connection: Connection) -> Iterator[str]:
    """The policy text must still be what each receipt says was shown."""
    now = {
        str(row[0]): (row[1], row[2], row[3], hashlib.sha256(row[4].encode()).hexdigest())
        for row in connection.execute(
            "SELECT p.id, v.document, v.version, p.section, p.content"
            " FROM passages p JOIN document_versions v ON v.id = p.version_id"
        )
    }
    for row in _entries(connection, "receipt"):
        for passage in row["body"].get("passages", []):
            shown = tuple(passage[f] for f in ("document", "version", "section", "content_hash"))
            if now.get(passage["passage_id"]) != shown:
                yield f"receipt {row['id']}: policy section {passage['section']} was changed"


def _stored(connection: Connection, value_id: str) -> FeatureValue | None:
    with connection.cursor(row_factory=class_row(FeatureValue)) as cursor:
        return cursor.execute("SELECT * FROM feature_values WHERE id = %s", [value_id]).fetchone()


def _agrees(item: Mapping[str, Any], customer_id: str, stored: FeatureValue) -> bool:
    return (
        item["name"] == stored.feature
        and item["definition_hash"] == stored.definition_hash
        and customer_id == stored.customer_id
        and item["happened_before"] == text(stored.happened_before)
        and item["known_up_to"] == stored.known_up_to
        and (item["value"] == stored.value or item["status"] == "too_old")
    )


def _rebuilt_wrong(connection: Connection, stored: FeatureValue) -> str | None:
    again = rebuild(connection, stored)
    if again.value != stored.value:
        return f"was {stored.value} but history gives {again.value}"
    rows = connection.execute("SELECT fact_id FROM feature_inputs WHERE value_id = %s", [stored.id])
    if {row[0] for row in rows} != set(again.fact_ids):
        return "lists different facts from the ones history gives"
    return None
