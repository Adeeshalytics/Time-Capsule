from typing import Any

import pytest

from capsule.quality import Check, Failure, failures


@pytest.mark.parametrize(
    ("check", "good", "bad"),
    [
        (Check("x", "present"), ["a", 0, False], [None, ""]),
        (Check("x", "number"), ["1", "-1.50", "0"], ["", "1e5", "NaN", " 1", "1.", 1, "٣", None]),
        (Check("x", "greater_than", 0), ["0.01"], ["0", "0.00", "-1", "abc", None]),
        (Check("x", "at_least", 0), ["0.00"], ["-0.01"]),
        (Check("x", "less_than", 10), ["9.99"], ["10"]),
        (Check("x", "at_most", "10.5"), ["10.50"], ["10.51"]),
        (Check("x", "in", ("LKR", "USD")), ["LKR"], ["lkr", "XYZ", None]),
    ],
    ids=lambda value: value.rule if isinstance(value, Check) else "",
)
def test_each_rule(check: Check, good: list[Any], bad: list[Any]) -> None:
    records = [{"x": value} for value in good + bad]
    assert [f.row for f in failures([check], records)] == list(range(len(good), len(records)))


def test_one_failure_per_record_in_check_order() -> None:
    checks = [Check("amount", "greater_than", 0), Check("currency", "in", ("LKR",))]
    records = [
        {"amount": "5", "currency": "XYZ"},
        {"amount": "5", "currency": "LKR"},
        {"amount": "-5", "currency": "XYZ"},
        {},
    ]
    amount = "amount must be greater than 0"
    assert failures(checks, records) == [
        Failure(0, "currency", "currency must be in LKR"),
        Failure(2, "amount", amount),
        Failure(3, "amount", amount),
    ]


def test_nothing_to_check() -> None:
    assert failures([], [{"x": "1"}]) == []
    assert failures([Check("x", "present")], []) == []
