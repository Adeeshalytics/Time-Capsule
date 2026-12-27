"""Finding the policy passages one caller may see, as they stood at any past moment."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg.rows import class_row

from capsule.database import Connection
from capsule.policies.similarity import Embedder

CANDIDATES = 20


@dataclass(frozen=True)
class Passage:
    id: UUID
    document: str
    version: int
    section: str
    content: str
    content_hash: str
    score: float


# Access and both clocks are settled before anything is ranked, so a passage the caller may not see
# can neither be returned nor push another one out. Access is always the caller's access now.
_SEARCH = """
WITH readable AS (
    SELECT document FROM (
        SELECT DISTINCT ON (document) document, allowed FROM document_grants
        WHERE caller = %(caller)s ORDER BY document, number DESC
    ) AS latest
    WHERE allowed AND document = ANY(%(documents)s)
), in_force AS (
    SELECT * FROM (
        SELECT DISTINCT ON (document) id, document, version, applies_until
        FROM document_versions
        WHERE document IN (SELECT document FROM readable)
          AND applies_from <= %(at)s AND learned_at <= %(known)s
        ORDER BY document, applies_from DESC, version DESC
    ) AS newest
    WHERE applies_until IS NULL OR applies_until > %(at)s
), visible AS (
    SELECT p.*, v.document, v.version FROM passages p JOIN in_force v ON v.id = p.version_id
), asked AS (
    SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS words
    FROM unnest(to_tsvector('english', %(query)s))
), by_words AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(visible.words, asked.words) DESC, id) AS place
    FROM visible, asked WHERE visible.words @@ asked.words
    ORDER BY place LIMIT %(candidates)s
), by_meaning AS (
    SELECT id, row_number() OVER (ORDER BY e.embedding <=> %(vector)s::vector, id) AS place
    FROM visible JOIN passage_embeddings e ON e.passage_id = id AND e.model = %(model)s
    ORDER BY place LIMIT %(candidates)s
)
SELECT id, document, version, section, content, content_hash,
       (coalesce(1.0 / (60 + w.place), 0) + coalesce(1.0 / (60 + m.place), 0))::float8 AS score
FROM visible LEFT JOIN by_words w USING (id) LEFT JOIN by_meaning m USING (id)
WHERE w.id IS NOT NULL OR m.id IS NOT NULL
ORDER BY score DESC, id
"""


def search(
    connection: Connection,
    query: str,
    *,
    caller: str,
    documents: Collection[str],
    at: datetime,
    known_at: datetime,
    embedder: Embedder,
    limit: int,
    vector: list[float] | None = None,
) -> list[Passage]:
    """The best passages in force at one moment, as known at another."""
    if vector is None:
        (vector,) = embedder.embed([query])
    with connection.cursor(row_factory=class_row(Passage)) as cursor:
        found = cursor.execute(
            _SEARCH.encode(),
            {
                "caller": caller,
                "documents": list(documents),
                "at": at,
                "known": known_at,
                "query": query,
                "vector": str(vector),
                "model": embedder.name,
                "candidates": CANDIDATES,
            },
        ).fetchall()
    return _rerank(query, found)[:limit]


def _rerank(query: str, found: list[Passage]) -> list[Passage]:
    """Prefer passages that cover more of the question, and those whose heading does."""
    wanted = _stems(query)
    if not wanted:
        return found

    def value(passage: Passage) -> float:
        heading = len(wanted & _stems(passage.section)) / len(wanted)
        body = len(wanted & _stems(passage.content)) / len(wanted)
        return passage.score * (1 + body + 2 * heading)

    return sorted(found, key=lambda passage: (-value(passage), str(passage.id)))


_COMMON = frozenset(
    word
    for line in ("a an and any at by for from in is it of on or", "the to was what when with")
    for word in line.split()
)


def _stems(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", text.lower())) - _COMMON
    return {re.sub(r"(ies|es|s)$", "", word) if len(word) > 3 else word for word in words}
