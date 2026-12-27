from pathlib import Path

import pytest

from experiments.feast_gap.lookups import by_created_time, by_event_time
from experiments.feast_gap.scenarios import (
    CUSTOMER_ID,
    DECIDED_AT,
    LATE_RECORD,
    SCENARIOS,
    SLOW_LOAD,
    Scenario,
)
from experiments.feast_gap.served import served_value
from experiments.feast_gap.store import create_store

each_scenario = pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)


@each_scenario
def test_served_value(tmp_path: Path, scenario: Scenario) -> None:
    assert served_value(tmp_path, scenario) is scenario.served


@each_scenario
def test_default_lookup(tmp_path: Path, scenario: Scenario) -> None:
    store = create_store(tmp_path, scenario.rows)
    assert by_event_time(store, CUSTOMER_ID, DECIDED_AT) is scenario.by_event_time


@each_scenario
def test_created_time_lookup(tmp_path: Path, scenario: Scenario) -> None:
    store = create_store(tmp_path, scenario.rows)
    assert by_created_time(store, CUSTOMER_ID, DECIDED_AT) is scenario.by_created_time


def test_default_lookup_returns_a_value_the_agent_never_saw(tmp_path: Path) -> None:
    served = served_value(tmp_path / "online", LATE_RECORD)
    store = create_store(tmp_path / "history", LATE_RECORD.rows)
    assert by_event_time(store, CUSTOMER_ID, DECIDED_AT) is not served
    assert by_created_time(store, CUSTOMER_ID, DECIDED_AT) is served


def test_created_time_lookup_misses_a_slow_online_load(tmp_path: Path) -> None:
    served = served_value(tmp_path / "online", SLOW_LOAD)
    store = create_store(tmp_path / "history", SLOW_LOAD.rows)
    assert by_created_time(store, CUSTOMER_ID, DECIDED_AT) is not served
