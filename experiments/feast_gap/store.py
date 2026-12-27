from datetime import timedelta
from pathlib import Path

import pandas as pd
from feast import Entity, FeatureStore, FeatureView, Field, FileSource, RepoConfig, ValueType
from feast.types import Bool

from experiments.feast_gap.scenarios import FEATURE, FEATURE_VIEW


def create_store(directory: Path, rows: pd.DataFrame) -> FeatureStore:
    """Create a local Feast project in `directory` that serves `rows`."""
    directory.mkdir(parents=True, exist_ok=True)
    data = directory / "devices.parquet"
    rows.to_parquet(data, index=False)

    store = FeatureStore(
        config=RepoConfig(
            project="feast_gap",
            provider="local",
            registry=str(directory / "registry.db"),
            offline_store={"type": "file"},
            online_store={"type": "sqlite", "path": str(directory / "online.db")},
            entity_key_serialization_version=3,
        )
    )
    customer = Entity(name="customer", join_keys=["customer_id"], value_type=ValueType.STRING)
    devices = FeatureView(
        name=FEATURE_VIEW,
        entities=[customer],
        ttl=timedelta(days=30),
        schema=[Field(name=FEATURE, dtype=Bool)],
        source=FileSource(
            path=str(data),
            timestamp_field="happened_at",
            created_timestamp_column="learned_at",
        ),
    )
    store.apply([customer, devices])
    return store
