"""Extraction hors ligne Feast du comportement KKBox, datée par instant de prédiction.

Une demande contient ``customer_key`` et ``prediction_at``. Un snapshot contient
``customer_key``, ``observed_through``, ``available_at``, ``batch_id``,
``feature_version`` et les quatre variables. Quand la source les fournit, il porte
aussi ``observation_end`` (fin de la période d'observation, = lendemain du dernier jour
observé) et ``published_at`` (date d'inscription du lot Gold dans le journal T09).

L'extraction renvoie une ligne par demande : les quatre variables du dernier snapshot
exploitable, ``observed_through``, ``available_at``, ``observation_end``,
``published_at``, ``batch_id``, ``feature_version``, ``availability_basis`` (origine de la
datation : ``publication``, ``replay`` ou ``snapshot``, pour une demande servie) et, pour
une demande sans variable disponible, le motif dans ``unavailable_reason``.

Un snapshot est exploitable pour une demande si :

- ``observed_through <= available_at <= prediction_at`` (jamais d'information future) ;
- son âge ``prediction_at - available_at`` est au plus ``max_snapshot_age``
  (fraîcheur d'observation) ;
- s'il vient de Gold : ``available_at - observed_through <= max_observation_lag`` et
  ``published_at - observation_end <= publish_lag_tolerance`` (fraîcheur de publication,
  distincte de la fraîcheur d'observation).

La politique de fraîcheur par défaut (``contract.DEFAULT_FRESHNESS_POLICY``) est une
proposition à valider par l'équipe ; elle est configurable (``--freshness-config``).
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from feast import FeatureStore
from feast.repo_config import RepoConfig

from .contract import (
    DEFAULT_FRESHNESS_POLICY,
    FreshnessPolicy,
    check_timezone,
    detect_collisions,
    policy_from_mapping,
    to_contract_time,
)
from .feature_definitions import (
    AVAILABILITY_BASES,
    FEATURE_TIMESTAMP,
    FEATURE_VERSION,
    FEATURES,
    SNAPSHOT_TIME_FIELDS,
    definitions,
)

KEY = "customer_key"
PREDICTION_TIME = "prediction_at"
SNAPSHOT_REQUIRED = {KEY, "observed_through", FEATURE_TIMESTAMP, "batch_id", "feature_version", *FEATURES}
SNAPSHOT_OPTIONAL = {"observation_end", "published_at"}
REQUEST_COLUMNS = {KEY, PREDICTION_TIME}
TIME_OUTPUTS = ("observed_through", FEATURE_TIMESTAMP, "observation_end", "published_at")
OUTPUT_METADATA = [*TIME_OUTPUTS, "batch_id", "feature_version", "availability_basis", "unavailable_reason"]
REASON_COLUMN = "unavailable_reason"
NO_SNAPSHOT = "no_snapshot_before_prediction"
NOT_IN_BATCH = "customer_not_in_batch"
SNAPSHOT_REQUIRED_ORDER = [KEY, "observed_through", FEATURE_TIMESTAMP, "batch_id",
                           "feature_version", *FEATURES]


def validate_keys(frame: pd.DataFrame) -> None:
    valid = frame[KEY].map(
        lambda value: isinstance(value, str)
        and value.startswith("kkbox:")
        and bool(value.removeprefix("kkbox:").strip())
    )
    if not valid.all():
        raise ValueError("customer_key doit être une clé KKBox non vide.")


def utc_column(frame: pd.DataFrame, name: str) -> pd.Series:
    """Instants du contrat : UTC, microseconde, sans valeur manquante."""
    try:
        return to_contract_time(frame[name])
    except ValueError as error:
        raise ValueError(f"{name} : {error}") from None


def validate_snapshots(frame: pd.DataFrame) -> pd.DataFrame:
    columns = set(frame.columns)
    if not (SNAPSHOT_REQUIRED <= columns <= SNAPSHOT_REQUIRED | SNAPSHOT_OPTIONAL):
        missing = sorted(SNAPSHOT_REQUIRED - columns)
        extra = sorted(columns - SNAPSHOT_REQUIRED - SNAPSHOT_OPTIONAL)
        raise ValueError(
            "Les snapshots doivent contenir les colonnes du contrat KKBox v1 "
            f"(manquantes : {missing}, en trop : {extra})."
        )
    frame = frame.copy()
    validate_keys(frame)
    # ``observation_end`` et ``published_at`` sont optionnels : fournis par Gold, ils ne le
    # sont pas toujours dans un fichier de snapshots. Une colonne fournie ne peut pas être
    # partiellement manquante.
    for name in list(SNAPSHOT_OPTIONAL):
        if name in frame.columns and frame[name].isna().all():
            frame = frame.drop(columns=name)
    for name in ("observed_through", FEATURE_TIMESTAMP, *SNAPSHOT_OPTIONAL):
        if name in frame.columns:
            frame[name] = utc_column(frame, name)
    if (frame["observed_through"] > frame[FEATURE_TIMESTAMP]).any():
        raise ValueError("Un snapshot est disponible avant la fin de son observation.")
    if "published_at" in frame.columns and (frame["published_at"] > frame[FEATURE_TIMESTAMP]).any():
        raise ValueError("Un snapshot est disponible avant la publication de son lot.")
    detect_collisions(frame, [KEY], FEATURE_TIMESTAMP, "snapshots")
    if not frame["batch_id"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
        raise ValueError("Chaque snapshot doit référencer son lot Gold.")
    if not frame["feature_version"].eq(FEATURE_VERSION).all():
        raise ValueError(f"Chaque snapshot doit porter feature_version = {FEATURE_VERSION}.")
    for name in FEATURES:
        if not pd.api.types.is_numeric_dtype(frame[name]) or pd.api.types.is_bool_dtype(frame[name]):
            raise ValueError(f"{name} doit être numérique.")
        column = frame[name].astype("float64")
        if ((column < 0) | column.isin([float("inf"), -float("inf")])).any():
            raise ValueError(f"{name} doit être positif ou nul, fini ou manquant.")
        frame[name] = column
    return frame


def validate_requests(requests: pd.DataFrame) -> pd.DataFrame:
    if requests.empty or set(requests.columns) != REQUEST_COLUMNS:
        raise ValueError("Fournir uniquement customer_key et prediction_at pour chaque demande.")
    requests = requests.copy().reset_index(drop=True)
    validate_keys(requests)
    requests[PREDICTION_TIME] = utc_column(requests, PREDICTION_TIME)
    detect_collisions(requests, [KEY], PREDICTION_TIME, "demandes")
    return requests


def _empty_snapshots(columns) -> pd.DataFrame:
    frame = pd.DataFrame({name: pd.Series([], dtype="float64") for name in FEATURES})
    frame[KEY] = pd.Series([], dtype="object")
    frame["batch_id"] = pd.Series([], dtype="object")
    frame["feature_version"] = pd.Series([], dtype="object")
    for name in ("observed_through", FEATURE_TIMESTAMP, *SNAPSHOT_OPTIONAL):
        frame[name] = pd.Series([], dtype="datetime64[ns, UTC]")
    if columns is not None:
        frame = frame[[column for column in frame.columns if column in set(columns)]]
    return frame


def evaluate_freshness(frame: pd.DataFrame, policy: FreshnessPolicy) -> pd.Series:
    """Motif de rejet de chaque couple demande × snapshot (chaîne vide = exploitable).

    Deux fraîcheurs distinctes :

    - fraîcheur d'observation : ``prediction_at - observed_through`` comparé à
      ``max_snapshot_age`` (la fenêtre observée ne doit pas être trop ancienne) ;
    - fraîcheur de publication : ``available_at - observed_through`` comparé à
      ``max_observation_lag`` (une donnée découverte bien après la fin de son observation
      est un backfill) et, si la source le fournit, ``published_at - observation_end``
      comparé à ``publish_lag_tolerance``.
    """
    age = frame[PREDICTION_TIME] - frame["observed_through"]
    limit = policy.max_snapshot_age_value()
    too_old = age > limit if not policy.max_snapshot_age_exclusive else age >= limit
    lag = frame[FEATURE_TIMESTAMP] - frame["observed_through"]
    lag_limit = policy.max_observation_lag_value()
    too_lagged = lag > lag_limit
    reason = pd.Series(None, index=frame.index, dtype="object")
    reason = reason.mask(too_lagged, f"observation_lag>{policy.max_observation_lag}")
    reason = reason.mask(too_old, f"stale_snapshot>{policy.max_snapshot_age}")
    if "published_at" in frame.columns:
        tolerance = policy.publish_lag_tolerance_value()
        observation_end = frame["observation_end"] if "observation_end" in frame.columns else frame["observed_through"]
        publish_lag = frame["published_at"] - observation_end
        late = publish_lag > tolerance if policy.publish_lag_tolerance_exclusive else publish_lag >= tolerance
        reason = reason.mask(late, f"late_publication>{policy.publish_lag_tolerance}")
    return reason.fillna("")


def select_snapshots(
    requests: pd.DataFrame, snapshots: pd.DataFrame, policy: FreshnessPolicy
) -> pd.DataFrame:
    """Pour chaque demande, le snapshot exploitable le plus récent (``available_at``).

    Renvoie une table indexée par index de demande, avec pour colonnes ``_snapshot``
    (position du snapshot retenu dans ``snapshots``, s'il existe) et ``_reason``
    (motif du refus le plus récent, ou ``no_snapshot_before_prediction``, ou vide
    quand la demande est servie).
    """
    left = requests.reset_index(drop=True).reset_index(names="_request")
    right = snapshots.reset_index(drop=True).reset_index(names="_snapshot")
    pairs = left.merge(right, on=KEY, how="inner")
    pairs = pairs.loc[pairs[FEATURE_TIMESTAMP] <= pairs[PREDICTION_TIME]].copy()
    best = pd.DataFrame({"_snapshot": pd.Series([None] * len(requests), index=range(len(requests)), dtype="object"),
                         "_reason": pd.Series(NO_SNAPSHOT, index=range(len(requests)), dtype="object")})
    best.index.name = "_request"
    if pairs.empty:
        return best
    pairs["_reason"] = evaluate_freshness(pairs, policy)
    pairs["_available"] = pairs[FEATURE_TIMESTAMP].astype("int64")
    ordered = pairs.sort_values(["_request", "_available", "_snapshot"],
                                ascending=[True, False, False], kind="mergesort")
    top = ordered.drop_duplicates("_request", keep="first").set_index("_request")
    for request in range(len(requests)):
        if request not in top.index:
            continue
        reason = top.at[request, "_reason"]
        if reason:
            best.at[request, "_reason"] = reason
        else:
            best.at[request, "_snapshot"] = int(top.at[request, "_snapshot"])
            best.at[request, "_reason"] = None
    return best


def validate_availability_basis(availability_basis: str) -> None:
    if availability_basis not in AVAILABILITY_BASES:
        raise ValueError(f"availability_basis doit valoir l'une de {AVAILABILITY_BASES}, pas {availability_basis!r}.")


def mark_absent(requests: pd.DataFrame, reasons: pd.Series, absent: pd.DataFrame | None) -> pd.Series:
    """Remplace ``no_snapshot_before_prediction`` par ``customer_not_in_batch`` pour les
    demandes ``absent`` (``customer_key``, ``prediction_at``) : client absent du lot lu."""
    if absent is None or absent.empty:
        return reasons
    absent = absent[[KEY, PREDICTION_TIME]].copy()
    absent[PREDICTION_TIME] = utc_column(absent, PREDICTION_TIME)
    keys = pd.MultiIndex.from_frame(requests[[KEY, PREDICTION_TIME]])
    hit = keys.isin(pd.MultiIndex.from_frame(absent)) & (reasons.to_numpy() == NO_SNAPSHOT)
    return reasons.mask(hit, NOT_IN_BATCH)


def extract(
    requests: pd.DataFrame,
    snapshots: pd.DataFrame,
    policy: FreshnessPolicy | None = None,
    availability_basis: str = "snapshot",
    absent: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Extraction Feast commune à l'apprentissage et au scoring par lot.

    Une ligne par demande, dans l'ordre des demandes. Sans snapshot exploitable :
    variables nulles, métadonnées nulles, motif dans ``unavailable_reason``
    (``customer_not_in_batch`` pour une demande listée dans ``absent``).
    ``availability_basis`` est recopié sur les demandes servies.
    """
    policy = policy or FreshnessPolicy()
    validate_availability_basis(availability_basis)
    requests = validate_requests(requests)
    if snapshots.empty:
        snapshots = _empty_snapshots(snapshots.columns)
    snapshots = validate_snapshots(snapshots).reset_index(drop=True)
    selection = select_snapshots(requests, snapshots, policy)

    result = requests.copy()
    result[REASON_COLUMN] = mark_absent(requests, selection["_reason"].reset_index(drop=True), absent).to_numpy()
    result[list(FEATURES)] = float("nan")
    for name in TIME_OUTPUTS:
        result[name] = pd.Series(pd.NaT, index=result.index, dtype="datetime64[ns, UTC]")
    result["batch_id"] = None
    result["feature_version"] = FEATURE_VERSION
    result["availability_basis"] = None

    served = selection.loc[selection["_reason"].isna()]
    if len(served):
        result.loc[served.index, "availability_basis"] = availability_basis
        chosen = snapshots.iloc[served["_snapshot"].astype(int).to_numpy()]
        chosen.index = served.index
        for name in FEATURES:
            result.loc[chosen.index, name] = chosen[name].astype("float64")
        result.loc[chosen.index, "batch_id"] = chosen["batch_id"].astype(object)
        result.loc[chosen.index, "observed_through"] = chosen["observed_through"].astype("datetime64[ns, UTC]")
        result.loc[chosen.index, FEATURE_TIMESTAMP] = chosen[FEATURE_TIMESTAMP].astype("datetime64[ns, UTC]")
        for name in SNAPSHOT_OPTIONAL:
            if name in chosen.columns:
                result.loc[chosen.index, name] = chosen[name].astype("datetime64[ns, UTC]")
    return _output(result, requests)


def _output(result: pd.DataFrame, requests: pd.DataFrame) -> pd.DataFrame:
    columns = [KEY, PREDICTION_TIME, *FEATURES, *OUTPUT_METADATA]
    result = result.reset_index(drop=True).loc[:, columns].copy()
    result["feature_version"] = FEATURE_VERSION
    for name in TIME_OUTPUTS:
        result[name] = pd.to_datetime(result[name], utc=True).astype("datetime64[ns, UTC]")
    for name in FEATURES:
        result[name] = result[name].astype("float64")
    return result


def feast_lookup(requests: pd.DataFrame, snapshots: pd.DataFrame) -> pd.DataFrame:
    """Jointure historique Feast sur des snapshots déjà restreints.

    Utilisée par les tests de régression : le chemin Feast et le chemin SQL Gold
    doivent rendre le même résultat pour un même ensemble de snapshots.
    """
    entities = requests.rename(columns={PREDICTION_TIME: "event_timestamp"})
    with TemporaryDirectory(prefix="t10-feast-") as directory:
        root = Path(directory)
        snapshot_path = root / "snapshots.parquet"
        snapshots.to_parquet(snapshot_path, index=False)
        time_fields = tuple(name for name in SNAPSHOT_TIME_FIELDS if name in snapshots.columns)
        customer, view, service = definitions(snapshot_path, time_fields)
        config = RepoConfig(
            project="pfa_customer_intelligence",
            provider="local",
            registry=str(root / "registry.db"),
            offline_store={"type": "file"},
            online_store=None,
        )
        store = FeatureStore(config=config)
        store.apply([customer, view, service])
        result = store.get_historical_features(entity_df=entities, features=service).to_df()
    # Feast renomme le timestamp de la vue (``available_at``) en ``event_timestamp`` : on le
    # fait passer pour ``prediction_at`` puis on restitue les snapshots retenus avec leur
    # ``available_at`` d'origine, joints par (customer_key, batch_id).
    result = result.rename(columns={"event_timestamp": PREDICTION_TIME})
    keep = snapshots[["customer_key", "batch_id", FEATURE_TIMESTAMP,
                      *(name for name in SNAPSHOT_OPTIONAL if name in snapshots.columns)]]
    result = result.drop(columns=[name for name in (FEATURE_TIMESTAMP, *SNAPSHOT_OPTIONAL)
                                   if name in result.columns], errors="ignore")
    result = result.merge(keep, on=["customer_key", "batch_id"], how="left", validate="many_to_one")
    return result


def extract_feast(
    requests: pd.DataFrame,
    snapshots: pd.DataFrame,
    policy: FreshnessPolicy | None = None,
    availability_basis: str = "snapshot",
    absent: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Chemin Feast de bout en bout : politique appliquée, jointure par Feast, restitution.

    Mêmes paramètres et même sortie que ``extract``.
    """
    policy = policy or FreshnessPolicy()
    validate_availability_basis(availability_basis)
    requests = validate_requests(requests)
    context = {"availability_basis": availability_basis, "absent": absent}
    if snapshots.empty:
        return extract(requests, snapshots, policy, **context)
    snapshots = validate_snapshots(snapshots).reset_index(drop=True)
    selection = select_snapshots(requests, snapshots, policy)
    allowed = selection["_snapshot"].dropna().astype(int)
    if allowed.empty:
        return extract(requests, snapshots.iloc[:0], policy, **context)
    candidates = snapshots.iloc[allowed.to_numpy()].copy()
    # La jointure Feast choisit elle-même le snapshot le plus récent disponible : on lui
    # soumet les seuls snapshots que la politique autorise, puis on relit sa sortie par
    # le même chemin que les snapshots (extract) pour les motifs et les métadonnées.
    looked = feast_lookup(requests, candidates)
    looked = looked.loc[looked["batch_id"].notna()].copy()
    if looked.empty:
        return extract(requests, snapshots.iloc[:0], policy, **context)
    looked["feature_version"] = FEATURE_VERSION
    ordered = [*SNAPSHOT_REQUIRED_ORDER,
               *(name for name in SNAPSHOT_OPTIONAL if name in looked.columns)]
    return extract(requests, looked[[column for column in ordered]], policy, **context)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshots", type=Path)
    source.add_argument("--gold", action="store_true", help="Lire le lot KKBox publié dans PostgreSQL.")
    parser.add_argument("--availability", choices=["publication", "replay"],
                        help="Avec --gold : lot publié à la date de prédiction (publication, défaut) "
                             "ou dernier lot en rejeu historique (replay).")
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timezone", default="UTC", help="Fuseau attendu (UTC pour ce contrat).")
    parser.add_argument("--max-snapshot-age", default=DEFAULT_FRESHNESS_POLICY["max_snapshot_age"],
                        help="Âge maximal accepté de available_at (ISO 8601, ex. P1D).")
    parser.add_argument("--freshness-config", type=Path,
                        help="Fichier JSON de politique de fraîcheur (voir contract.DEFAULT_FRESHNESS_POLICY).")
    args = parser.parse_args()
    if args.availability and not args.gold:
        parser.error("--availability n'est accepté qu'avec --gold.")
    if check_timezone(args.timezone) != "UTC":
        parser.error("Le contrat KKBox v1 fixe le fuseau UTC.")
    policy_values = json.loads(args.freshness_config.read_text(encoding="utf-8")) if args.freshness_config else {}
    policy_values["max_snapshot_age"] = args.max_snapshot_age
    policy = policy_from_mapping(policy_values)

    repo = Path(__file__).resolve().parents[2]
    output = args.output.resolve()
    if output.is_relative_to(repo):
        parser.error("La sortie contenant des clés clients doit être hors du dépôt.")
    if output.exists():
        parser.error("Utiliser un nouveau fichier de sortie.")
    requests = validate_requests(pd.read_parquet(args.requests))
    if args.gold:
        from .gold import read_gold

        availability = args.availability or "publication"
        snapshots, absent = read_gold(requests, availability=availability)
        result = extract(requests, snapshots, policy, availability_basis=availability, absent=absent)
    else:
        result = extract(requests, pd.read_parquet(args.snapshots), policy)
    result.to_parquet(output, index=False)


if __name__ == "__main__":
    main()
