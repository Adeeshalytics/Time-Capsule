from datetime import datetime

from feast import FeatureStore


def by_event_time(store: FeatureStore, customer_id: str, at: datetime) -> bool:
    """Look up `new_device` as of `at` with Feast's default settings."""
    raise NotImplementedError


def by_created_time(store: FeatureStore, customer_id: str, at: datetime) -> bool:
    """Look up `new_device` as of `at`, ignoring rows learned after `at`."""
    raise NotImplementedError
