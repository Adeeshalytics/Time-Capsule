"""Policy documents: every version kept, with the dates it applied and who may read it."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from capsule.database import Connection
from capsule.definitions import Context
from capsule.policies.similarity import Embedder


class ChangedVersion(ValueError):
    """A stored version was loaded again with different content."""


class _Header(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    version: int = Field(ge=1)
    applies_from: AwareDatetime
    applies_until: AwareDatetime | None = None


@dataclass(frozen=True)
class PolicyFile:
    document: str
    version: int
    applies_from: datetime
    applies_until: datetime | None
    content: str

    @property
    def sections(self) -> list[tuple[str, str]]:
        """Each `##` heading with its text."""
        parts = re.split(r"^## +(.+)$", self.content, flags=re.MULTILINE)
        return [
            (heading.strip(), body.strip())
            for heading, body in zip(parts[1::2], parts[2::2], strict=True)
        ]


def read_policy(path: Path) -> PolicyFile:
    text = path.read_text("utf-8").replace("\r\n", "\n")
    match = re.fullmatch(r"---\n(.*?)\n---\n(.*)", text, flags=re.DOTALL)
    if match is None:
        raise ValueError(f"{path}: must start with a header between two lines of ---")
    header = _Header.model_validate(yaml.safe_load(match[1]))
    policy = PolicyFile(**header.model_dump(), content=match[2].strip() + "\n")
    if not policy.sections:
        raise ValueError(f"{path}: has no ## sections")
    return policy


def add_version(connection: Connection, policy: PolicyFile, embedder: Embedder) -> bool:
    """Store a policy version with its passages. Returns False if it was already stored."""
    content_hash = _hash(policy.content)
    vectors = embedder.embed([f"{heading}. {body}" for heading, body in policy.sections])
    with connection.transaction():
        # The lock that receipts take, so no receipt can miss a version it should have seen.
        connection.execute("SELECT pg_advisory_xact_lock(7203114, 3)")
        stored = connection.execute(
            "SELECT content_hash, applies_from, applies_until FROM document_versions"
            " WHERE document = %s AND version = %s",
            [policy.document, policy.version],
        ).fetchone()
        if stored is not None:
            if stored != (content_hash, policy.applies_from, policy.applies_until):
                raise ChangedVersion(
                    f"{policy.document} {policy.version} is stored with other content or dates."
                    " Give the change a new version"
                )
            return False
        row = connection.execute(
            "INSERT INTO document_versions"
            " (document, version, content, content_hash, applies_from, applies_until)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            [
                policy.document,
                policy.version,
                policy.content,
                content_hash,
                policy.applies_from,
                policy.applies_until,
            ],
        ).fetchone()
        assert row is not None
        for number, ((heading, body), vector) in enumerate(
            zip(policy.sections, vectors, strict=True), start=1
        ):
            passage = connection.execute(
                "INSERT INTO passages (version_id, number, section, content, content_hash)"
                " VALUES (%s, %s, %s, %s, %s) RETURNING id",
                [row[0], number, heading, body, _hash(body)],
            ).fetchone()
            assert passage is not None
            connection.execute(
                "INSERT INTO passage_embeddings VALUES (%s, %s, %s::vector)",
                [passage[0], embedder.name, str(vector)],
            )
    return True


def set_access(connection: Connection, caller: str, document: str, *, allowed: bool) -> bool:
    """Let a caller read a document, or stop it. Returns False if nothing changed."""
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(7203114, 3)")
        row = connection.execute(
            "SELECT allowed FROM document_grants WHERE caller = %s AND document = %s"
            " ORDER BY number DESC LIMIT 1",
            [caller, document],
        ).fetchone()
        if (row[0] if row else False) == allowed:
            return False
        connection.execute(
            "INSERT INTO document_grants (document, caller, allowed) VALUES (%s, %s, %s)",
            [document, caller, allowed],
        )
    return True


def readable_documents(connection: Connection, caller: str) -> list[str]:
    rows = connection.execute(
        "SELECT document FROM (SELECT DISTINCT ON (document) document, allowed"
        " FROM document_grants WHERE caller = %s ORDER BY document, number DESC) AS latest"
        " WHERE allowed ORDER BY document",
        [caller],
    )
    return [row[0] for row in rows]


def apply_access(connection: Connection, context: Context) -> int:
    """Make stored access match the context file. Returns how many grants changed."""
    wanted = {
        (caller, document)
        for caller, access in context.access.items()
        for document in access.documents
    }
    stored = connection.execute("SELECT DISTINCT caller, document FROM document_grants").fetchall()
    return sum(
        set_access(connection, caller, document, allowed=(caller, document) in wanted)
        for caller, document in sorted(wanted | {(row[0], row[1]) for row in stored})
    )


def _hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()
