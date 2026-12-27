"""What a changed definition means for the agents and receipts that rely on it."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from capsule.definitions.models import Context, Feature, SourceModel

if TYPE_CHECKING:
    from collections.abc import Iterator


class Verdict(StrEnum):
    SAFE = "safe"
    WARNING = "warning"
    BREAKING = "breaking"


@dataclass(frozen=True)
class Change:
    verdict: Verdict
    where: str
    what: str

    def __str__(self) -> str:
        return f"{self.verdict}: {self.where}: {self.what}"


def compare(old: Context, new: Context) -> list[Change]:
    """Every difference that matters, most serious first."""
    found = [
        *_features(old, new),
        *_sources(old, new),
        *_access(old, new),
        *_documents(old, new),
        *_personal(old, new),
    ]
    order = [Verdict.BREAKING, Verdict.WARNING, Verdict.SAFE]
    return sorted(
        found, key=lambda change: (order.index(change.verdict), change.where, change.what)
    )


def _features(old: Context, new: Context) -> Iterator[Change]:
    for name in old.features.keys() - new.features.keys():
        yield Change(Verdict.BREAKING, name, "feature removed or renamed")
    for name in new.features.keys() - old.features.keys():
        yield Change(Verdict.SAFE, name, "feature added")
    for name in old.features.keys() & new.features.keys():
        yield from _feature(name, old.features[name], new.features[name])


def _feature(name: str, old: Feature, new: Feature) -> Iterator[Change]:
    changed = [
        label
        for label, field in [
            ("source", "source"),
            ("formula", "compute"),
            ("column", "column"),
            ("window", "window"),
        ]
        if getattr(old, field) != getattr(new, field)
    ]
    if changed:
        parts = ", ".join(changed)
        if new.version > old.version:
            what = f"{parts} changed and published as version {new.version}"
            yield Change(Verdict.WARNING, name, what)
        else:
            what = f"{parts} changed; publish it as version {old.version + 1}"
            yield Change(Verdict.BREAKING, name, what)
    elif new.version != old.version:
        yield Change(Verdict.WARNING, name, "version changed but the calculation did not")
    if new.max_age < old.max_age:
        yield Change(Verdict.WARNING, name, "allowed age made shorter; more values may be too old")
    elif new.max_age > old.max_age:
        yield Change(Verdict.WARNING, name, "allowed age made longer; agents may get older values")


def _sources(old: Context, new: Context) -> Iterator[Change]:
    for name in old.sources.keys() - new.sources.keys():
        yield Change(Verdict.BREAKING, name, "source removed or renamed")
    for name in new.sources.keys() - old.sources.keys():
        yield Change(Verdict.SAFE, name, "source added")
    for name in old.sources.keys() & new.sources.keys():
        yield from _source(name, old.sources[name], new.sources[name])


def _source(name: str, old: SourceModel, new: SourceModel) -> Iterator[Change]:
    for label, field in [("topic", "topic"), ("key", "key"), ("event time", "event_time")]:
        if getattr(old, field) != getattr(new, field):
            yield Change(Verdict.BREAKING, name, f"{label} changed")
    for column in old.columns.keys() | new.columns.keys():
        if column not in new.columns:
            yield Change(Verdict.BREAKING, name, f"column {column} removed")
        elif column not in old.columns:
            yield Change(Verdict.SAFE, name, f"column {column} added")
        elif old.columns[column] != new.columns[column]:
            yield Change(Verdict.BREAKING, name, f"column {column} changed type")
    for check in new.checks:
        if check not in old.checks:
            yield Change(
                Verdict.WARNING, name, f"check added: {check.column} {check.rule}; more may be held"
            )
    for check in old.checks:
        if check not in new.checks:
            yield Change(
                Verdict.WARNING, name, f"check removed: {check.column} {check.rule}; less is caught"
            )
    if old.max_bad_rows != new.max_bad_rows:
        yield Change(Verdict.WARNING, name, "limit on bad rows changed")


def _access(old: Context, new: Context) -> Iterator[Change]:
    for caller in old.access.keys() | new.access.keys():
        kept = new.features.keys()
        lost = (old.features_for(caller) & kept) - new.features_for(caller)
        gained = (new.features_for(caller) & old.features.keys()) - old.features_for(caller)
        before, after = old.access.get(caller), new.access.get(caller)
        old_documents = set(before.documents) if before else set()
        new_documents = set(after.documents) if after else set()
        lost |= old_documents - new_documents
        gained |= new_documents - old_documents
        old_receipts, new_receipts = (a.receipts if a else None for a in (before, after))
        if old_receipts and not new_receipts:
            lost |= {"receipts"}
        if new_receipts and not old_receipts:
            gained |= {"receipts"}
        if lost:
            yield Change(Verdict.SAFE, caller, f"loses access to {', '.join(sorted(lost))}")
        if gained:
            yield Change(Verdict.WARNING, caller, f"gains access to {', '.join(sorted(gained))}")


def _documents(old: Context, new: Context) -> Iterator[Change]:
    for name in old.documents.keys() - new.documents.keys():
        yield Change(Verdict.BREAKING, name, "documents removed or renamed")
    for name in new.documents.keys() - old.documents.keys():
        yield Change(Verdict.SAFE, name, "documents added")
    for name in old.documents.keys() & new.documents.keys():
        if old.documents[name] != new.documents[name]:
            yield Change(Verdict.WARNING, name, "documents path or number of passages changed")


def _personal(old: Context, new: Context) -> Iterator[Change]:
    for name in set(old.personal_data) - set(new.personal_data):
        yield Change(Verdict.BREAKING, name, "no longer personal; new values would be readable")
    for name in set(new.personal_data) - set(old.personal_data):
        yield Change(Verdict.WARNING, name, "now personal; facts already stored stay readable")
