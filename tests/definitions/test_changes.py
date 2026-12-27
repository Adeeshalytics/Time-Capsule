from collections.abc import Callable
from typing import Any

import pytest

from capsule.definitions import Context, Verdict, compare
from capsule.definitions.lock import Lock, feature_hash
from tests.definitions.helpers import definition

type Edit = Callable[[dict[str, Any]], object]


def changed(edit: Edit) -> Context:
    whole = definition()
    edit(whole)
    return Context.model_validate(whole)


OLD = Context.model_validate(definition())
COUNT = "txn_count_24h"
SAFE, WARNING, BREAKING = Verdict.SAFE, Verdict.WARNING, Verdict.BREAKING

CASES: list[tuple[str, Edit, Verdict, str]] = [
    (
        "feature added",
        lambda d: d["features"].update(txn_count_1h=d["features"][COUNT] | {"window": "1h"}),
        SAFE,
        "feature added",
    ),
    ("feature removed", lambda d: d["features"].pop(COUNT), BREAKING, "removed or renamed"),
    (
        "window changed",
        lambda d: d["features"][COUNT].update(window="12h"),
        BREAKING,
        "window changed; publish it as version 2",
    ),
    (
        "window changed in a new version",
        lambda d: d["features"][COUNT].update(window="12h", version=2),
        WARNING,
        "window changed and published as version 2",
    ),
    (
        "formula changed",
        lambda d: d["features"]["countries_7d"].update(compute="first_seen_within"),
        BREAKING,
        "formula changed",
    ),
    (
        "column changed",
        lambda d: d["features"]["avg_amount_30d"].update(column="amount"),
        BREAKING,
        "column changed",
    ),
    ("age shorter", lambda d: d["features"][COUNT].update(max_age="5m"), WARNING, "made shorter"),
    ("age longer", lambda d: d["features"][COUNT].update(max_age="1h"), WARNING, "made longer"),
    (
        "check added",
        lambda d: d["sources"]["transactions"]["checks"].append(
            {"column": "merchant", "rule": "present"}
        ),
        WARNING,
        "check added: merchant present",
    ),
    (
        "check removed",
        lambda d: d["sources"]["transactions"]["checks"].pop(),
        WARNING,
        "check removed: country present",
    ),
    ("topic", lambda d: d["sources"]["devices"].update(topic="x"), BREAKING, "topic changed"),
    (
        "column removed",
        lambda d: d["sources"]["transactions"]["columns"].pop("merchant"),
        BREAKING,
        "column merchant removed",
    ),
    (
        "access removed",
        lambda d: d["access"]["fraud-agent"].update(features=["new_device"]),
        SAFE,
        "loses access to avg_amount_30d, countries_7d, txn_count_24h",
    ),
    (
        "access added",
        lambda d: d["access"]["auditor"].update(features=["new_device"]),
        WARNING,
        "gains access to new_device",
    ),
    ("no longer personal", lambda d: d["personal_data"].remove("name"), BREAKING, "readable"),
    ("documents removed", lambda d: _drop_documents(d), BREAKING, "documents removed"),
]


def _drop_documents(whole: dict[str, Any]) -> None:
    whole["documents"].clear()
    for access in whole["access"].values():
        access.pop("documents", None)


@pytest.mark.parametrize(
    ("edit", "verdict", "what"), [case[1:] for case in CASES], ids=[case[0] for case in CASES]
)
def test_each_change(edit: Edit, verdict: Verdict, what: str) -> None:
    changes = compare(OLD, changed(edit))
    assert changes[0].verdict is verdict
    assert any(what in change.what for change in changes)


def test_no_change() -> None:
    assert compare(OLD, OLD) == []


def test_every_calculation_change_gives_a_new_feature_hash() -> None:
    before = feature_hash(COUNT, OLD.features[COUNT])
    for edit, same in [
        ({"window": "12h"}, False),
        ({"version": 2}, False),
        ({"max_age": "1h"}, True),
    ]:
        new = changed(lambda d, edit=edit: d["features"][COUNT].update(edit))  # type: ignore[misc]
        assert (feature_hash(COUNT, new.features[COUNT]) == before) is same


def test_a_lock_gives_back_its_context() -> None:
    assert Lock.model_validate_json(Lock.of(OLD).text()).context == OLD
