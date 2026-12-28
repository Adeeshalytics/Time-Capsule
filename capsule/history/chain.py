"""A signed chain over added facts, so a changed, removed or inserted row can be found."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING

from psycopg.rows import class_row, dict_row

from capsule.canonical import digest
from capsule.database import Connection
from capsule.signing import Signer, Verifier

if TYPE_CHECKING:
    from capsule.history.store import Fact

PURPOSE = "facts"
START = "0" * 64


def add_link(connection: Connection, facts: Sequence[Fact], signer: Signer) -> None:
    last = connection.execute(
        "SELECT link, hash FROM fact_links ORDER BY link DESC LIMIT 1"
    ).fetchone()
    link, previous_hash = (last[0] + 1, last[1]) if last else (1, START)
    first, final = facts[0].position, facts[-1].position
    facts_hash = _hash_facts(facts)
    link_hash = _hash_link(link, first, final, facts_hash, previous_hash)
    connection.execute(
        "INSERT INTO fact_links VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        [
            link,
            first,
            final,
            facts_hash,
            previous_hash,
            link_hash,
            signer.key_id,
            signer.sign(PURPOSE, link_hash),
        ],
    )


def verify_facts(connection: Connection, verifier: Verifier) -> list[str]:
    """Describe everything wrong with the stored history. An empty list means it is intact."""
    from capsule.history.store import Fact

    # Read before the links, so facts that arrive during the check do not look unsigned.
    newest = connection.execute("SELECT coalesce(max(position), 0) FROM facts").fetchone()
    assert newest is not None

    problems: list[str] = []
    previous_hash, next_link, next_position = START, 1, 1
    with connection.cursor(row_factory=dict_row) as cursor:
        links = cursor.execute("SELECT * FROM fact_links ORDER BY link").fetchall()
    for row in links:
        name = f"link {row['link']}"
        if row["link"] != next_link:
            problems.append(f"{name}: expected link {next_link}")
        if row["first_position"] != next_position:
            problems.append(f"{name}: expected to start at position {next_position}")
        if row["previous_hash"] != previous_hash:
            problems.append(f"{name}: does not follow the link before it")
        with connection.cursor(row_factory=class_row(Fact)) as facts_cursor:
            facts = facts_cursor.execute(
                "SELECT * FROM facts WHERE position BETWEEN %s AND %s ORDER BY position",
                [row["first_position"], row["last_position"]],
            ).fetchall()
        facts_hash = _hash_facts(facts)
        if facts_hash != row["facts_hash"]:
            problems.append(
                f"{name}: facts {row['first_position']}-{row['last_position']} were changed"
            )
        link_hash = _hash_link(
            row["link"],
            row["first_position"],
            row["last_position"],
            row["facts_hash"],
            row["previous_hash"],
        )
        if link_hash != row["hash"]:
            problems.append(f"{name}: the link was changed")
        if not verifier.accepts(row["key_id"], PURPOSE, row["hash"], bytes(row["signature"])):
            problems.append(f"{name}: the signature is not valid")
        previous_hash = row["hash"]
        next_link, next_position = row["link"] + 1, row["last_position"] + 1
    unsigned = connection.execute(
        "SELECT count(*) FILTER (WHERE position < 1),"
        " count(*) FILTER (WHERE position BETWEEN %s AND %s) FROM facts",
        [next_position, newest[0]],
    ).fetchone()
    assert unsigned is not None
    if unsigned[0]:
        problems.append(f"{unsigned[0]} facts before position 1 are not signed")
    if unsigned[1]:
        problems.append(f"{unsigned[1]} facts after position {next_position - 1} are not signed")
    return problems


def _hash_facts(facts: Sequence[Fact]) -> str:
    return digest([asdict(fact) for fact in facts])


def _hash_link(link: int, first: int, last: int, facts_hash: str, previous_hash: str) -> str:
    return digest(
        {
            "link": link,
            "first_position": first,
            "last_position": last,
            "facts_hash": facts_hash,
            "previous_hash": previous_hash,
        }
    )
