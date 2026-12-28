from capsule.explain.decision import Explanation, FeatureAnswer


def as_text(explanation: Explanation) -> str:
    """The three answers side by side, for a terminal."""
    e = explanation
    lines = [
        f"Case       {e.case_id}, customer {e.customer_id}",
        f"Decision   {e.outcome.upper()} at {e.decided_at:%Y-%m-%d %H:%M:%S %Z}"
        f" by {e.agent} {e.agent_version}",
        f"Reason     {e.reason}",
        f"Receipt    {'valid' if e.genuine else 'NOT VALID: changed after it was signed'}",
        "",
        f"{'':<16} {'served':<12} {'known then':<12} {'true then':<12}",
    ]
    for answer in e.features:
        cells = [_served(answer), _show(answer.known), _show(answer.true)]
        causes = ", ".join(answer.causes)
        lines.append(f"{answer.name:<16} {cells[0]:<12} {cells[1]:<12} {cells[2]:<12} {causes}")
    facts = {fact.fact_id: fact for answer in e.features for fact in answer.facts}
    if facts:
        lines += ["", "Learned after the agent was answered"]
    for fact in sorted(facts.values(), key=lambda fact: fact.position):
        lines.append(
            f"  {fact.kind} {fact.source_key} revision {fact.revision}:"
            f" happened {fact.happened_at:%Y-%m-%d %H:%M}, learned {fact.learned_at:%Y-%m-%d %H:%M}"
        )
    if e.erased:
        lines += ["", "This customer's personal data was erased, so it cannot be fully explained"]
    if e.passages:
        lines += ["", "Policy shown to the agent"]
    for passage in e.passages:
        cited = "  (cited)" if passage.cited else ""
        lines.append(f"  {passage.document} {passage.version}: {passage.section}{cited}")
    if e.dropped_citations:
        lines.append(f"  WARNING: {len(e.dropped_citations)} citations were not on any receipt")
    return "\n".join(lines)


def _served(answer: FeatureAnswer) -> str:
    return answer.served if answer.served is not None else answer.status.replace("_", " ")


def _show(value: str | None) -> str:
    return "unknown" if value is None else value
