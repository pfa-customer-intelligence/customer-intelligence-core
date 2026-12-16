"""Versioned offline Feast view for dated KKBox feature snapshots."""

from pathlib import Path

from feast import Entity, FeatureService, FeatureView, Field, FileSource, ValueType
from feast.types import Float64, String, UnixTimestamp

FEATURE_VERSION = "kkbox_behavior_v1"
FEATURES = (
    "transaction_count_30d",
    "paid_amount_30d",
    "listening_days_30d",
    "listening_seconds_30d",
)
#: Timestamp Feast de la vue : instant où les valeurs du snapshot étaient connues.
FEATURE_TIMESTAMP = "available_at"
#: Métadonnées portées par chaque snapshot, restituées telles quelles par l'extraction.
SNAPSHOT_TIME_FIELDS = ("observed_through", "published_at", "observation_end")
#: Origine de la datation d'une ligne servie (colonne ``availability_basis``) : lecture du
#: Gold au journal de publication, lecture du Gold en rejeu historique, fichier de snapshots.
AVAILABILITY_BASES = ("publication", "replay", "snapshot")


def definitions(snapshot_path: Path, time_fields: tuple[str, ...] = SNAPSHOT_TIME_FIELDS):
    """Entité, vue et service Feast ; ``time_fields`` : métadonnées temporelles présentes
    dans le fichier (un snapshot rejoué n'a ni ``published_at`` ni ``observation_end``)."""
    customer = Entity(name="customer", join_keys=["customer_key"], value_type=ValueType.STRING)
    source = FileSource(path=str(snapshot_path.resolve()), timestamp_field=FEATURE_TIMESTAMP)
    view = FeatureView(
        name=FEATURE_VERSION,
        entities=[customer],
        # Pas de TTL : la fraîcheur est une politique explicite (contract.FreshnessPolicy),
        # appliquée avant la jointure Feast, et non une constante cachée dans la vue.
        ttl=None,
        schema=[
            *(Field(name=name, dtype=Float64) for name in FEATURES),
            *(Field(name=name, dtype=UnixTimestamp) for name in time_fields),
            Field(name="batch_id", dtype=String),
            Field(name="feature_version", dtype=String),
        ],
        source=source,
        online=False,
    )
    service = FeatureService(name="kkbox_churn_v1", features=[view])
    return customer, view, service
