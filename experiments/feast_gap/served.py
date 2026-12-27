from datetime import timedelta
from pathlib import Path

from experiments.feast_gap.scenarios import CUSTOMER_ID, FEATURE, FEATURE_VIEW, Scenario
from experiments.feast_gap.store import create_store


def served_value(directory: Path, scenario: Scenario) -> bool:
    """Load the online store with what was known at `loaded_at`, then read it back."""
    rows = scenario.rows
    store = create_store(directory, rows[rows["learned_at"] <= scenario.loaded_at])
    store.materialize(
        start_date=scenario.loaded_at - timedelta(days=1),
        end_date=scenario.loaded_at,
    )
    response = store.get_online_features(
        features=[f"{FEATURE_VIEW}:{FEATURE}"],
        entity_rows=[{"customer_id": CUSTOMER_ID}],
    )
    value = response.to_dict()[FEATURE][0]
    if value is None:
        raise LookupError(f"nothing served for {CUSTOMER_ID}")
    return bool(value)
