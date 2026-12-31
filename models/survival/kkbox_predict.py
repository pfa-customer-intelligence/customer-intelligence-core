"""Survie conditionnelle KKBox à 90, 180 et 365 jours, à une date ``as_of``.

Pour un membre abonné à ``as_of``, d'ancienneté T (jours depuis l'inscription) :

    P(encore abonné à T + h | abonné à T) = S(T + h | x) / S(T | x)

avec le modèle ``kkbox_survival_v1`` et les variables connues à l'entrée du membre. Seules les
transactions datées avant ``as_of`` sont lues. Une probabilité reste **nulle**, avec un motif :

| Motif | Condition |
| --- | --- |
| ``no_current_subscription`` | la dernière expiration connue précède ``as_of`` |
| ``invalid_tenure`` | inscription inconnue, ou postérieure à ``as_of`` |
| ``departed_before`` | un départ a déjà été observé : le modèle estime le premier départ, pas le suivant |
| ``horizon_beyond_follow_up`` | T + h dépasse la durée maximale vue à l'apprentissage ; seuls ces horizons restent nuls |

Les membres sont traités par blocs : la règle de départ de T11 n'est pas chargée pour tous à la fois.
L'empreinte du modèle est vérifiée avant chargement (pickle).
"""

import argparse
import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from .kkbox import DURATION_UNIT, build_durations
from .kkbox_train import (
    FEATURE_VERSION, FEATURES, HORIZONS_DAYS, MEMBER_COLUMNS, MODEL_FILE, SURVIVAL_VERSION, TRANSACTION_COLUMNS,
    KkboxSurvivalModel, entry_features,
)
from .train import file_digest, output_outside_repo

BLOCK_SIZE = 100_000
SURVIVAL_COLUMNS = [f"survival_{h}d" for h in HORIZONS_DAYS]
OUTPUT_COLUMNS = ["customer_key", "as_of", "tenure_days", *SURVIVAL_COLUMNS, "horizon_unit", "model_version",
                  "data_origin", "model_sha256", "unavailable_reason"]


def load_model(model_dir: Path) -> tuple[KkboxSurvivalModel, dict]:
    metadata = json.loads((Path(model_dir) / "model_metadata.json").read_text(encoding="utf-8"))
    if metadata.get("survival_version") != SURVIVAL_VERSION:
        raise ValueError(f"Modèle refusé : {SURVIVAL_VERSION} attendu.")
    if metadata.get("feature_version") != FEATURE_VERSION or metadata.get("features") != FEATURES:
        raise ValueError(f"Le modèle doit utiliser le même contrat de variables ({FEATURE_VERSION}).")
    path = Path(model_dir) / MODEL_FILE
    if file_digest(path) != metadata.get("model_sha256"):
        raise ValueError("Le modèle ne correspond pas à l'empreinte du manifeste.")
    with path.open("rb") as handle:
        model = pickle.load(handle)  # empreinte vérifiée juste avant
    if not isinstance(model, KkboxSurvivalModel):
        raise ValueError("Artefact de modèle inattendu.")
    return model, metadata


def conditional_survival(model: KkboxSurvivalModel, frame: pd.DataFrame, tenure, horizons) -> np.ndarray:
    """Matrice membres × horizons de S(T + h) / S(T) ; aucun masque : l'appelant écarte les horizons trop longs."""
    start = np.asarray(tenure, dtype="float64")
    end = start[:, None] + np.asarray(horizons, dtype="float64")[None, :]
    return np.exp(-(model.baseline.at(end) - model.baseline.at(start)[:, None]) * model.relative_risk(frame)[:, None])


def member_state(transactions: pd.DataFrame, members: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame:
    """Par membre : ancienneté à ``as_of``, variables d'entrée et motif commun à tous les horizons."""
    state = entry_features(transactions, members)
    valid = transactions.loc[pd.to_numeric(transactions["is_cancel"], errors="coerce").eq(0)]
    last = pd.to_datetime(valid["membership_expire_date"]).groupby(valid["msno"].astype(str)).max()
    # Départ observable : fenêtre de 30 jours couverte la veille de ``as_of``.
    durations, _ = build_durations(transactions, members, as_of - pd.Timedelta(days=1))
    departed = set(durations.loc[durations["event"].eq(1), "customer_key"])
    state["customer_key"] = "kkbox:" + state["msno"]
    state["tenure_days"] = (as_of - state["registration_init_time"]).dt.days.astype("float64")
    reason = pd.Series(pd.NA, index=state.index, dtype="string")
    reason[state["msno"].map(last) < as_of] = "no_current_subscription"
    reason[reason.isna() & (state["tenure_days"].isna() | (state["tenure_days"] < 0))] = "invalid_tenure"
    reason[reason.isna() & state["customer_key"].isin(departed)] = "departed_before"
    state["unavailable_reason"] = reason
    return state


def predict(state: pd.DataFrame, model: KkboxSurvivalModel, metadata: dict, as_of: pd.Timestamp) -> pd.DataFrame:
    output = pd.DataFrame({"customer_key": state["customer_key"], "as_of": as_of, "tenure_days": state["tenure_days"]})
    output[SURVIVAL_COLUMNS] = np.nan
    reason = state["unavailable_reason"].copy()
    scored = reason.isna()
    if scored.any():
        tenure = state.loc[scored, "tenure_days"].to_numpy()
        values = conditional_survival(model, state.loc[scored], tenure, HORIZONS_DAYS)
        outside = tenure[:, None] + np.asarray(HORIZONS_DAYS)[None, :] > model.max_training_duration
        output.loc[scored, SURVIVAL_COLUMNS] = np.where(outside, np.nan, values)
        beyond = scored.copy()
        beyond[scored] = outside.any(axis=1)
        reason[beyond] = "horizon_beyond_follow_up"
    output["horizon_unit"] = DURATION_UNIT
    for name in ("model_version", "data_origin", "model_sha256"):
        output[name] = metadata[name]
    output["unavailable_reason"] = reason
    return output[OUTPUT_COLUMNS]


def blocks(transactions_path: Path, members_path: Path, as_of: pd.Timestamp, customers_path: Path | None = None,
           size: int = BLOCK_SIZE, extra_columns=()):
    """Transactions antérieures à ``as_of`` et fiches, par blocs de membres.

    ``customers_path`` : Parquet avec ``customer_key``, pour se limiter à ces membres.
    """
    import duckdb

    connection = duckdb.connect()
    connection.execute("SET memory_limit='3GB'; SET threads=4; SET preserve_insertion_order=false")
    day = as_of.date().isoformat()
    source = f"read_parquet('{transactions_path}') WHERE is_cancel = 0 AND transaction_date < DATE '{day}'"
    limit = (f" AND msno IN (SELECT substr(customer_key, 7) FROM read_parquet('{customers_path}'))"
             if customers_path is not None else "")
    connection.execute(f"CREATE TEMP TABLE kept AS SELECT msno, (row_number() OVER (ORDER BY msno) - 1) // {int(size)} "
                       f"AS block FROM (SELECT DISTINCT msno FROM {source}{limit})")
    count = connection.execute("SELECT COALESCE(max(block) + 1, 0) FROM kept").fetchone()[0]
    columns = ", ".join([*TRANSACTION_COLUMNS, *extra_columns])
    for block in range(count):
        transactions = connection.execute(
            f"SELECT {columns} FROM (SELECT * FROM read_parquet('{transactions_path}') WHERE transaction_date < DATE '{day}') "
            f"SEMI JOIN (SELECT msno FROM kept WHERE block = {block}) USING (msno)").df()
        members = connection.execute(
            f"SELECT {', '.join(MEMBER_COLUMNS)} FROM read_parquet('{members_path}') "
            f"SEMI JOIN (SELECT msno FROM kept WHERE block = {block}) USING (msno)").df()
        yield transactions, members
    connection.close()


def run_prediction(transactions_path: Path, members_path: Path, model_dir: Path, output_path: Path, as_of,
                   customers_path: Path | None = None, size: int = BLOCK_SIZE) -> pd.DataFrame:
    output = output_outside_repo(output_path)
    if output.exists():
        raise ValueError("Choisir un nouveau fichier de prédictions.")
    model, metadata = load_model(model_dir)
    as_of = pd.Timestamp(as_of).normalize()
    parts = [predict(member_state(transactions, members, as_of), model, metadata, as_of)
             for transactions, members in blocks(transactions_path, members_path, as_of, customers_path, size)]
    if not parts:
        raise ValueError("Aucun membre avec une transaction avant la date demandée.")
    predictions = pd.concat(parts, ignore_index=True)
    predictions.to_parquet(output, index=False)
    return predictions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("transactions", "members", "model-dir", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--as-of", type=pd.Timestamp, required=True)
    parser.add_argument("--customers", type=Path, help="Parquet avec customer_key : se limiter à ces membres.")
    args = parser.parse_args()
    try:
        frame = run_prediction(args.transactions, args.members, args.model_dir, args.output, args.as_of, args.customers)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps({"membres": len(frame), "motifs": frame["unavailable_reason"].fillna("calculée").value_counts().to_dict(),
                      "moyennes": frame[SURVIVAL_COLUMNS].mean().to_dict()}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
