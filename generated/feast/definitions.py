# Generated from fraud-context 1.0.0. Do not edit.
from datetime import timedelta

from feast import Entity, FeatureView, Field, ValueType
from feast.infra.offline_stores.contrib.postgres_offline_store.postgres_source import (
    PostgreSQLSource,
)
from feast.types import Bool, Int64, String

customer = Entity(
    name="customer", join_keys=["customer_id"], value_type=ValueType.STRING
)

avg_amount_30d = FeatureView(
    name="avg_amount_30d_v1",
    description="Average amount_lkr of transactions in the last 30d",
    entities=[customer],
    ttl=timedelta(minutes=1440),
    schema=[
        Field(name="value", dtype=String),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="avg_amount_30d_v1_source",
        query="""
            SELECT customer_id, value::text AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'avg_amount_30d' AND definition_hash = '3536390a01072c9bc7b98324649a5e2dce53af1980b168a54f887f47de102b5c'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "3536390a01072c9bc7b98324649a5e2dce53af1980b168a54f887f47de102b5c"},
)

countries_7d = FeatureView(
    name="countries_7d_v1",
    description="Number of different country values in transactions in the last 7d",
    entities=[customer],
    ttl=timedelta(minutes=1440),
    schema=[
        Field(name="value", dtype=Int64),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="countries_7d_v1_source",
        query="""
            SELECT customer_id, value::bigint AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'countries_7d' AND definition_hash = '30c6b98bae28c4bcd63391e5d4a156bce0fa62cc44d2aebaee912e3e90419ee1'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "30c6b98bae28c4bcd63391e5d4a156bce0fa62cc44d2aebaee912e3e90419ee1"},
)

new_device = FeatureView(
    name="new_device_v1",
    description="Whether any device_id in devices was first seen in the last 1d",
    entities=[customer],
    ttl=timedelta(minutes=15),
    schema=[
        Field(name="value", dtype=Bool),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="new_device_v1_source",
        query="""
            SELECT customer_id, value::boolean AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'new_device' AND definition_hash = '36a1f228d42c7c55439809edccf9f01820e8ab1c2885bfd6a6f77200ea4f8b13'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "36a1f228d42c7c55439809edccf9f01820e8ab1c2885bfd6a6f77200ea4f8b13"},
)

txn_count_24h = FeatureView(
    name="txn_count_24h_v1",
    description="Number of transactions in the last 1d",
    entities=[customer],
    ttl=timedelta(minutes=15),
    schema=[
        Field(name="value", dtype=Int64),
        Field(name="feature_value_id", dtype=String),
    ],
    source=PostgreSQLSource(
        name="txn_count_24h_v1_source",
        query="""
            SELECT customer_id, value::bigint AS value, id::text AS feature_value_id,
                   happened_before, calculated_at
            FROM feature_values
            WHERE feature = 'txn_count_24h' AND definition_hash = 'fb9360c6e5bec89d312623ece3a689f729aa8d63a38258554126b73eac73099e'
        """,
        timestamp_field="happened_before",
        created_timestamp_column="calculated_at",
    ),
    tags={"definition": "fb9360c6e5bec89d312623ece3a689f729aa8d63a38258554126b73eac73099e"},
)

FEATURE_VIEWS = [
    avg_amount_30d,
    countries_7d,
    new_device,
    txn_count_24h,
]
