"""Versioned offline Feast views for dated KKBox feature snapshots."""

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
#: Variables v2 (T37), calculées par ``kkbox_v2.py``. Les quatre variables v1 gardent leur définition.
FEATURE_VERSION_V2 = "kkbox_behavior_v2"
FEATURE_FAMILIES_V2 = {
    "paiements sur 30 jours": ("transaction_count_30d", "paid_amount_30d"),
    "abonnement en cours": (
        "plan_days", "plan_list_price", "plan_paid_amount", "plan_discount", "plan_price_per_day", "plan_auto_renew",
        "payment_method_id",
    ),
    "historique des transactions": (
        "transaction_count_total", "cancel_count_total", "churn_count_total", "days_since_last_transaction",
        "days_since_last_cancel", "cancelled_after_last_payment", "auto_renew_share", "plan_change_count",
        "price_change_count",
    ),
    "ancienneté": ("days_since_registration", "days_since_first_transaction"),
    "écoute": (
        "listening_days_30d", "listening_seconds_30d",
        "listening_days_7d", "listening_days_90d", "listening_seconds_7d", "listening_seconds_90d",
        "unique_tracks_7d", "unique_tracks_30d", "unique_tracks_90d",
        "completed_share_7d", "completed_share_30d", "completed_share_90d",
        "days_since_last_listening", "listening_days_change", "listening_seconds_change",
    ),
    "canal d'inscription": ("registered_via",),
}
FEATURES_V2 = (*FEATURES, *(name for names in FEATURE_FAMILIES_V2.values() for name in names if name not in FEATURES))
#: Timestamp Feast de la vue : instant où les valeurs du snapshot étaient connues.
FEATURE_TIMESTAMP = "available_at"
#: Métadonnées portées par chaque snapshot, restituées telles quelles par l'extraction.
SNAPSHOT_TIME_FIELDS = ("observed_through", "published_at", "observation_end")
#: Origine de la datation d'une ligne servie (colonne ``availability_basis``) : lecture du
#: Gold au journal de publication, lecture du Gold en rejeu historique, fichier de snapshots.
AVAILABILITY_BASES = ("publication", "replay", "snapshot")


def definitions(snapshot_path: Path, time_fields: tuple[str, ...] = SNAPSHOT_TIME_FIELDS,
                version: str = FEATURE_VERSION):
    """Entité, vue et service Feast ; ``time_fields`` : métadonnées temporelles présentes
    dans le fichier (un snapshot rejoué n'a ni ``published_at`` ni ``observation_end``). ``version`` : v1 par défaut, ou v2."""
    features, service_name = {FEATURE_VERSION: (FEATURES, "kkbox_churn_v1"),
                              FEATURE_VERSION_V2: (FEATURES_V2, "kkbox_churn_v2")}[version]
    customer = Entity(name="customer", join_keys=["customer_key"], value_type=ValueType.STRING)
    source = FileSource(path=str(snapshot_path.resolve()), timestamp_field=FEATURE_TIMESTAMP)
    view = FeatureView(
        name=version,
        entities=[customer],
        # Pas de TTL : la fraîcheur est une politique explicite (contract.FreshnessPolicy),
        # appliquée avant la jointure Feast, et non une constante cachée dans la vue.
        ttl=None,
        schema=[
            *(Field(name=name, dtype=Float64) for name in features),
            *(Field(name=name, dtype=UnixTimestamp) for name in time_fields),
            Field(name="batch_id", dtype=String),
            Field(name="feature_version", dtype=String),
        ],
        source=source,
        online=False,
    )
    service = FeatureService(name=service_name, features=[view])
    return customer, view, service
