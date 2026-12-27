"""One customer's phone history, arriving on time, late, or before a slow online load."""

from dataclasses import dataclass
from datetime import UTC, datetime

import pandas as pd

CUSTOMER_ID = "customer-1042"
FEATURE_VIEW = "customer_devices"
FEATURE = "new_device"


def _at(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 1, hour, minute, tzinfo=UTC)


DECIDED_AT = _at(10, 10)


@dataclass(frozen=True)
class Scenario:
    name: str
    learned_at: datetime
    loaded_at: datetime
    served: bool
    by_event_time: bool
    by_created_time: bool

    @property
    def rows(self) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "customer_id": [CUSTOMER_ID, CUSTOMER_ID],
                FEATURE: [False, True],
                "happened_at": [_at(8, 0), _at(9, 40)],
                "learned_at": [_at(8, 0), self.learned_at],
            }
        )


ON_TIME = Scenario(
    name="on time",
    learned_at=_at(9, 41),
    loaded_at=_at(10, 0),
    served=True,
    by_event_time=True,
    by_created_time=True,
)
LATE_RECORD = Scenario(
    name="late record",
    learned_at=_at(10, 25),
    loaded_at=_at(10, 0),
    served=False,
    by_event_time=True,
    by_created_time=False,
)
SLOW_LOAD = Scenario(
    name="slow load",
    learned_at=_at(10, 5),
    loaded_at=_at(10, 0),
    served=False,
    by_event_time=True,
    by_created_time=True,
)
SCENARIOS = [ON_TIME, LATE_RECORD, SLOW_LOAD]
