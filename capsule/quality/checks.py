"""Checks on the values in each record, run by Pandera over a whole batch."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

type Rule = Literal["present", "number", "greater_than", "at_least", "less_than", "at_most", "in"]

_NUMBER = re.compile(r"-?\d{1,18}(\.\d{1,6})?", re.ASCII)


@dataclass(frozen=True)
class Check:
    column: str
    rule: Rule
    value: Any = None

    def __str__(self) -> str:
        if self.rule in ("present", "number"):
            return f"{self.column} must be {self.rule if self.rule == 'present' else 'a number'}"
        wanted = ", ".join(map(str, self.value)) if self.rule == "in" else self.value
        return f"{self.column} must be {self.rule.replace('_', ' ')} {wanted}"

    def passes(self, value: object) -> bool:
        if value is None or value == "":
            return False
        return _RULES[self.rule](value, self.value)


def _number(value: object) -> Decimal | None:
    return Decimal(value) if isinstance(value, str) and _NUMBER.fullmatch(value) else None


def _compare(compare: Callable[[Decimal, Decimal], bool]) -> Callable[[object, Any], bool]:
    def check(value: object, limit: Any) -> bool:
        number = _number(value)
        return number is not None and compare(number, Decimal(str(limit)))

    return check


_RULES: dict[str, Callable[[object, Any], bool]] = {
    "present": lambda value, _: True,
    "number": lambda value, _: _number(value) is not None,
    "greater_than": _compare(lambda number, limit: number > limit),
    "at_least": _compare(lambda number, limit: number >= limit),
    "less_than": _compare(lambda number, limit: number < limit),
    "at_most": _compare(lambda number, limit: number <= limit),
    "in": lambda value, allowed: value in allowed,
}


@dataclass(frozen=True)
class Failure:
    row: int
    column: str
    detail: str


def failures(checks: Sequence[Check], records: Sequence[Mapping[str, Any]]) -> list[Failure]:
    """The first failed check of each bad record, in the order the checks are written."""
    if not checks or not records:
        return []
    # Loaded here because it takes seconds, and most commands check nothing.
    import pandas as pd
    import pandera.pandas as pa

    columns = list(dict.fromkeys(check.column for check in checks))
    frame = pd.DataFrame(
        {name: pd.Series([r.get(name) for r in records], dtype=object) for name in columns}
    )
    schema = pa.DataFrameSchema(
        {
            name: pa.Column(
                object,
                nullable=True,
                checks=[
                    _as_pandera(number, c) for number, c in enumerate(checks) if c.column == name
                ],
            )
            for name in columns
        }
    )
    try:
        schema.validate(frame, lazy=True)
    except pa.errors.SchemaErrors as error:
        cases = error.failure_cases
        first: dict[int, int] = {}
        for row, name in zip(cases["index"], cases["check"], strict=True):
            number = int(str(name).removeprefix("check-"))
            first[int(row)] = min(number, first.get(int(row), number))
        return [
            Failure(row, checks[number].column, str(checks[number]))
            for row, number in sorted(first.items())
        ]
    return []


def _as_pandera(number: int, check: Check) -> Any:
    import pandera.pandas as pa

    return pa.Check(
        lambda column: column.map(check.passes).astype(bool),
        name=f"check-{number}",
        error=f"check-{number}",
        ignore_na=False,
    )
