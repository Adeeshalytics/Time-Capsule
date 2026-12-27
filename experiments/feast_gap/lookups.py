from datetime import datetime

import pandas as pd
from feast import FeatureStore

from experiments.feast_gap.scenarios import FEATURE, FEATURE_VIEW


def by_event_time(store: FeatureStore, customer_id: str, at: datetime) -> bool:
    """Look up `new_device` as of `at` with Feast's default settings."""
    return _look_up(store, customer_id, at, filter_by_created_timestamp=False)


def by_created_time(store: FeatureStore, customer_id: str, at: datetime) -> bool:
    """Look up `new_device` as of `at`, ignoring rows learned after `at`."""
    return _look_up(store, customer_id, at, filter_by_created_timestamp=True)


def _look_up(
    store: FeatureStore, customer_id: str, at: datetime, *, filter_by_created_timestamp: bool
) -> bool:
    found = store.get_historical_features(
        entity_df=pd.DataFrame({"customer_id": [customer_id], "event_timestamp": [at]}),
        features=[f"{FEATURE_VIEW}:{FEATURE}"],
        filter_by_created_timestamp=filter_by_created_timestamp,
    ).to_df()
    value = found[FEATURE].iloc[0]
    if pd.isna(value):
        raise LookupError(f"no value for {customer_id} at {at.isoformat()}")
    return bool(value)
