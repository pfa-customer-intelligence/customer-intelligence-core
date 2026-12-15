"""Règles temporelles et de fraîcheur du contrat KKBox v1 (T10).

Un seul format d'instant est accepté dans tout le contrat : UTC, à la microseconde,
la précision des colonnes ``timestamp``/``timestamptz`` de PostgreSQL. Un instant plus
fin est refusé (pas de troncature silencieuse) ; un instant valide est normalisé à
cette précision avant toute requête, pour que deux demandes ou deux snapshots
qu'une base ramènerait au même instant soient détectés comme une collision.

La fraîcheur est une politique, pas une constante du code : seule la valeur par
défaut, proposée en attendant l'accord de l'équipe, vit ici. Elle est exposée dans
le contrat (``docs/contracts/kkbox-feast-v1.md``) et rappelée dans chaque sortie
(``freshness_policy``).
"""

from dataclasses import dataclass
from datetime import timezone

import pandas as pd

#: Fuseau unique du contrat. Les sources KKBox n'ont pas de fuseau : une date est lue en UTC.
CONTRACT_TIMEZONE = "UTC"

#: Précision PostgreSQL des colonnes ``timestamp`` et ``timestamptz`` : la microseconde.
POSTGRES_PRECISION = "us"

#: Politique de fraîcheur des snapshots, **à faire valider par l'équipe** (point ouvert T10).
#: - ``max_snapshot_age`` : âge maximal de l'observation à la date de prédiction, c'est-à-dire
#:   ``prediction_at - observed_through`` (fraîcheur d'observation : une donnée dont la
#:   fenêtre s'est arrêtée il y a plus longtemps n'est plus utilisée) ;
#: - ``max_snapshot_age_exclusive`` : vrai si l'âge égal à ``max_snapshot_age`` est déjà refusé ;
#: - ``max_observation_lag`` : délai maximal accepté entre la fin d'observation
#:   (``observed_through``) et la disponibilité de la donnée (``available_at``) : c'est la
#:   fraîcheur de publication, distincte de la fraîcheur d'observation ;
#: - ``publish_lag_tolerance`` : délai maximal accepté entre la fin de la période
#:   d'observation (``observation_end``, lendemain du dernier jour observé) et la publication
#:   du lot Gold (``published_at``) ;
#: - ``publish_lag_tolerance_exclusive`` : vrai si le dépassement strict est une anomalie.
DEFAULT_FRESHNESS_POLICY = {
    "max_snapshot_age": "P1D",
    "max_snapshot_age_exclusive": False,
    "max_observation_lag": "P2D",
    "publish_lag_tolerance": "P30D",
    "publish_lag_tolerance_exclusive": True,
}


@dataclass(frozen=True)
class FreshnessPolicy:
    """Politique de fraîcheur, en durées ISO 8601 (``P1D``) pour rester lisible et sérialisable."""

    max_snapshot_age: str = DEFAULT_FRESHNESS_POLICY["max_snapshot_age"]
    max_snapshot_age_exclusive: bool = DEFAULT_FRESHNESS_POLICY["max_snapshot_age_exclusive"]
    max_observation_lag: str = DEFAULT_FRESHNESS_POLICY["max_observation_lag"]
    publish_lag_tolerance: str = DEFAULT_FRESHNESS_POLICY["publish_lag_tolerance"]
    publish_lag_tolerance_exclusive: bool = DEFAULT_FRESHNESS_POLICY["publish_lag_tolerance_exclusive"]

    def __post_init__(self) -> None:
        for name in ("max_snapshot_age", "max_observation_lag", "publish_lag_tolerance"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.startswith("P") or value == "P":
                raise ValueError(f"fraîcheur : {name} doit être une durée ISO 8601 (ex. P1D).")
            _duration(value)
        for name in ("max_snapshot_age_exclusive", "publish_lag_tolerance_exclusive"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"fraîcheur : {name} doit être un booléen.")

    def as_dict(self) -> dict:
        return {
            "max_snapshot_age": self.max_snapshot_age,
            "max_snapshot_age_exclusive": self.max_snapshot_age_exclusive,
            "max_observation_lag": self.max_observation_lag,
            "publish_lag_tolerance": self.publish_lag_tolerance,
            "publish_lag_tolerance_exclusive": self.publish_lag_tolerance_exclusive,
        }

    def max_snapshot_age_value(self) -> pd.Timedelta:
        return _duration(self.max_snapshot_age)

    def max_observation_lag_value(self) -> pd.Timedelta:
        return _duration(self.max_observation_lag)

    def publish_lag_tolerance_value(self) -> pd.Timedelta:
        return _duration(self.publish_lag_tolerance)


def _duration(value: str) -> pd.Timedelta:
    delta = pd.Timedelta(value)
    if pd.isna(delta) or delta <= pd.Timedelta(0):
        raise ValueError(f"fraîcheur : durée invalide {value!r}.")
    return delta


def policy_from_mapping(values: dict | None) -> FreshnessPolicy:
    """Construit une politique depuis un dictionnaire partiel (interface en ligne de commande)."""
    if not values:
        return FreshnessPolicy()
    unknown = set(values) - set(DEFAULT_FRESHNESS_POLICY)
    if unknown:
        raise ValueError(f"fraîcheur : champs inconnus {sorted(unknown)}.")
    return FreshnessPolicy(**{**DEFAULT_FRESHNESS_POLICY, **values})


def check_timezone(value: str) -> str:
    """Vérifie qu'un fuseau IANA (ou UTC) existe et le rend tel quel."""
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(value)
    except Exception as error:  # pragma: no cover - dépend du système de fuseaux
        raise ValueError(f"Fuseau horaire inconnu : {value!r}.") from error
    return value


def to_contract_time(column: pd.Series) -> pd.Series:
    """Instants à la précision du contrat, dans le fuseau du contrat.

    - refuse les valeurs manquantes : un instant du contrat est obligatoire ;
    - accepte un timestamp avec fuseau, ou une chaîne ISO 8601 sans fuseau (lue en UTC) ;
    - refuse tout instant que la normalisation à la précision PostgreSQL modifierait
      (sous-microseconde) : pas de troncature silencieuse ;
    - renvoie une colonne ``datetime64[ns, UTC]``.
    """
    if column.isna().any():
        raise ValueError("Un instant du contrat est obligatoire sur chaque ligne.")
    if pd.api.types.is_datetime64_any_dtype(column) and not isinstance(column.dtype, pd.DatetimeTZDtype):
        raise ValueError("Un instant du contrat doit porter un fuseau horaire.")
    if isinstance(column.dtype, pd.DatetimeTZDtype):
        normalized = column.dt.tz_convert(CONTRACT_TIMEZONE).astype("datetime64[ns, UTC]")
    else:
        normalized = pd.to_datetime(column, utc=True, format="ISO8601")
    if normalized.isna().any():
        raise ValueError("Instant illisible dans le contrat.")
    as_python = [value.to_pydatetime() for value in normalized]
    # Un aller-retour par l'instant Python (UTC, microseconde) garde la précision PostgreSQL ;
    # s'il change la valeur, c'est qu'elle portait une précision plus fine : on refuse au lieu
    # de tronquer silencieusement.
    roundtrip = pd.Series(
        [pd.Timestamp(value.astimezone(timezone.utc)).tz_convert(CONTRACT_TIMEZONE) for value in as_python],
        index=column.index,
        dtype="datetime64[ns, UTC]",
    )
    if (roundtrip != normalized).any():
        raise ValueError("Instant hors précision PostgreSQL (microseconde) : refusé.")
    return normalized


def detect_collisions(frame: pd.DataFrame, keys: list[str], time_column: str, label: str) -> None:
    """Détecte les doublons de clé et d'instant après normalisation à la précision PostgreSQL."""
    duplicated = frame.duplicated([*keys, time_column], keep=False)
    if duplicated.any():
        sample = frame.loc[duplicated, [*keys, time_column]].head(3).to_dict("records")
        raise ValueError(
            f"Collision de {label} au même instant (précision PostgreSQL) : {sample}."
        )
