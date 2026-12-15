"""Versioned offline Feast view for dated KKBox feature snapshots."""

from datetime import timedelta
from pathlib import Path

from feast import Entity, FeatureService, FeatureView, Field, FileSource, ValueType
from feast.types import Float64, String

FEATURE_VERSION = "kkbox_behavior_v1"
FEATURES = (
    "transaction_count_30d",
    "paid_amount_30d",
    "listening_days_30d",
    "listening_seconds_30d",
)
FEATURE_TIMESTAMP = "available_at"


def definitions(snapshot_path: Path):
    customer = Entity(name="customer", join_keys=["customer_key"], value_type=ValueType.STRING)
    source = FileSource(path=str(snapshot_path.resolve()), timestamp_field=FEATURE_TIMESTAMP)
    view = FeatureView(
        name=FEATURE_VERSION,
        entities=[customer],
        ttl=timedelta(days=1),
        schema=[
            *(Field(name=name, dtype=Float64) for name in FEATURES),
            Field(name="batch_id", dtype=String),
        ],
        source=source,
        online=False,
    )
    service = FeatureService(name="kkbox_churn_v1", features=[view])
    return customer, view, service
