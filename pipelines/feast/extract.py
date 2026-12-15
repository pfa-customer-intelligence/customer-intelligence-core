"""Retrieve the same dated features for training and batch scoring."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from feast import FeatureStore
from feast.repo_config import RepoConfig

from .feature_definitions import FEATURES, FEATURE_TIMESTAMP, FEATURE_VERSION, definitions

KEY = "customer_key"
PREDICTION_TIME = "prediction_at"
SNAPSHOT_COLUMNS = {KEY, "observed_through", FEATURE_TIMESTAMP, "batch_id", *FEATURES}
REQUEST_COLUMNS = {KEY, PREDICTION_TIME}


def validate_keys(frame: pd.DataFrame) -> None:
    valid = frame[KEY].map(
        lambda value: isinstance(value, str)
        and value.startswith("kkbox:")
        and bool(value.removeprefix("kkbox:").strip())
    )
    if not valid.all():
        raise ValueError("customer_key doit être une clé KKBox non vide.")


def utc_column(frame: pd.DataFrame, name: str) -> pd.Series:
    column = frame[name]
    if not isinstance(column.dtype, pd.DatetimeTZDtype) or column.isna().any():
        raise ValueError(f"{name} doit contenir des timestamps avec fuseau, sans valeur manquante.")
    return column.dt.tz_convert("UTC").astype("datetime64[ns, UTC]")


def validate_snapshots(frame: pd.DataFrame) -> pd.DataFrame:
    if set(frame.columns) != SNAPSHOT_COLUMNS:
        raise ValueError("Les snapshots doivent contenir les colonnes du contrat KKBox v1.")
    frame = frame.copy()
    validate_keys(frame)
    frame[FEATURE_TIMESTAMP] = utc_column(frame, FEATURE_TIMESTAMP)
    frame["observed_through"] = utc_column(frame, "observed_through")
    if (frame["observed_through"] > frame[FEATURE_TIMESTAMP]).any():
        raise ValueError("Un snapshot est disponible avant la fin de son observation.")
    if frame.duplicated([KEY, FEATURE_TIMESTAMP]).any():
        raise ValueError("Plusieurs snapshots pour la même clé et le même instant de disponibilité.")
    if not frame["batch_id"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
        raise ValueError("Chaque snapshot doit référencer son lot Gold.")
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
    requests = requests.copy()
    validate_keys(requests)
    requests[PREDICTION_TIME] = utc_column(requests, PREDICTION_TIME)
    if requests.duplicated([KEY, PREDICTION_TIME]).any():
        raise ValueError("Les demandes de scoring doivent être uniques.")
    return requests


def extract(requests: pd.DataFrame, snapshots: pd.DataFrame) -> pd.DataFrame:
    requests = validate_requests(requests)
    snapshots = validate_snapshots(snapshots)
    if snapshots.empty:
        return requests.assign(**dict.fromkeys(FEATURES, float("nan")), batch_id=None,
                               feature_version=FEATURE_VERSION)
    entities = requests.rename(columns={PREDICTION_TIME: "event_timestamp"})

    with TemporaryDirectory(prefix="t10-feast-") as directory:
        root = Path(directory)
        snapshot_path = root / "snapshots.parquet"
        snapshots.to_parquet(snapshot_path, index=False)
        customer, view, service = definitions(snapshot_path)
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

    result = result.rename(columns={"event_timestamp": PREDICTION_TIME})
    result = requests.merge(result, on=[KEY, PREDICTION_TIME], how="left", validate="one_to_one")
    result["feature_version"] = FEATURE_VERSION
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshots", type=Path)
    source.add_argument("--gold", action="store_true", help="Lire le lot KKBox publié dans PostgreSQL.")
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    output = args.output.resolve()
    if output.is_relative_to(repo):
        parser.error("La sortie contenant des clés clients doit être hors du dépôt.")
    if output.exists():
        parser.error("Utiliser un nouveau fichier de sortie.")
    requests = validate_requests(pd.read_parquet(args.requests))
    if args.gold:
        from .gold import read_gold

        snapshots = read_gold(requests)
    else:
        snapshots = pd.read_parquet(args.snapshots)
    result = extract(requests, snapshots)
    result.to_parquet(output, index=False)


if __name__ == "__main__":
    main()
