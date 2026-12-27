from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from capsule.database import Connection
from capsule.receipts.ledger import add_entry, is_genuine, text
from capsule.signing import Signer


class DecisionRefused(ValueError):
    pass


@dataclass(frozen=True)
class DecisionInput:
    case_id: str
    outcome: str
    reason: str
    receipt_ids: Sequence[UUID]
    agent: str
    agent_version: str
    model: str
    prompt_hash: str
    code_version: str
    inputs: Mapping[str, str] = field(default_factory=dict)
    """What the agent was asked to decide, which a replay needs as well as the receipts."""
    citations: Sequence[str] = ()
    """Policy passages the agent says it relied on."""
    recommended: str | None = None
    """What the agent chose, when a person had the last word."""


def record_decision(
    connection: Connection, signer: Signer, *, caller: str, decision: DecisionInput
) -> tuple[UUID, datetime]:
    """Record a decision against the receipts it was based on. Without a valid one it is refused."""
    receipt_ids = sorted(set(decision.receipt_ids))
    if not receipt_ids:
        raise DecisionRefused("a decision needs at least one receipt")
    with connection.transaction():
        rows = connection.execute(
            "SELECT id, case_id, caller, customer_id FROM receipts WHERE id = ANY(%s)",
            [receipt_ids],
        ).fetchall()
        # The same message for each case, so a caller cannot probe for other teams' receipts.
        usable = {row[0] for row in rows if row[1] == decision.case_id and row[2] == caller}
        if missing := [str(i) for i in receipt_ids if i not in usable]:
            raise DecisionRefused(f"no such receipt for this case: {', '.join(missing)}")
        customers = {row[3] for row in rows}
        if len(customers) != 1:
            raise DecisionRefused("the receipts are for different customers")
        for receipt_id in receipt_ids:
            if not is_genuine(connection, receipt_id, signer.verifier):
                raise DecisionRefused(f"receipt {receipt_id} was changed after it was signed")
        customer_id = customers.pop()
        shown = {
            str(row[0])
            for row in connection.execute(
                "SELECT passage_id FROM receipt_passages WHERE receipt_id = ANY(%s)", [receipt_ids]
            )
        }
        cited = sorted(set(decision.citations))
        decided_at: datetime | None = None

        def make_body(_: UUID, now: datetime) -> dict[str, Any]:
            nonlocal decided_at
            decided_at = now
            return {
                "caller": caller,
                "case_id": decision.case_id,
                "customer_id": customer_id,
                "outcome": decision.outcome,
                "reason": decision.reason,
                "receipt_ids": [str(i) for i in receipt_ids],
                "agent": decision.agent,
                "agent_version": decision.agent_version,
                "model": decision.model,
                "prompt_hash": decision.prompt_hash,
                "code_version": decision.code_version,
                "inputs": dict(decision.inputs),
                "citations": [c for c in cited if c in shown],
                "dropped_citations": [c for c in cited if c not in shown],
                "recommended": decision.recommended or decision.outcome,
                "decided_at": text(now),
            }

        decision_id, _ = add_entry(connection, "decision", make_body, signer)
        assert decided_at is not None
        connection.execute(
            "INSERT INTO decisions VALUES (%s, %s, %s, %s, %s, %s)",
            [decision_id, decision.case_id, customer_id, caller, decision.outcome, decided_at],
        )
        connection.execute(
            "INSERT INTO decision_receipts SELECT %s, unnest(%s::uuid[])",
            [decision_id, receipt_ids],
        )
    return decision_id, decided_at
