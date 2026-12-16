"""Valeur client (CLV) Telco à horizon fini, à partir de la survie conditionnelle T12.

Pour un client d'ancienneté actuelle T, de revenu mensuel ``Monthly Charge`` et pour
m = 1..H (mois) :

    revenue_clv = monthly_revenue × Σ S(T + m) / S(T) × (1 + r)^(-m/12)

Le revenu est supposé constant et encaissé en fin de mois m ; r est le taux
d'actualisation annuel. ``margin_clv`` = ``revenue_clv`` × taux de marge, seulement si un
taux est fourni : aucun coût ni marge n'existe dans la source. Les montants restent dans
l'unité monétaire de la source (``amount_unit = source``). Contrat :
``docs/contracts/clv-v1.md``.

Une CLV non calculable reste **nulle** (jamais 0, jamais une somme tronquée) avec un motif
dans ``unavailable_reason``, par ordre de priorité :

| Motif | Condition |
| --- | --- |
| ``invalid_tenure`` | ancienneté manquante ou négative |
| ``no_features`` | aucune variable de ``survival_features_v1`` renseignée |
| ``already_churned`` | ``Churn = 1`` : le client est déjà parti |
| ``invalid_revenue`` | ``Monthly Charge`` manquante, non numérique ou négative |
| ``horizon_beyond_follow_up`` | T + H dépasse l'ancienneté maximale vue à l'apprentissage |

La ``CLTV`` d'IBM ne sert jamais d'entrée : elle n'est qu'une référence de cohérence,
comparée sur la partition test de T12 (``evaluate_against_cltv``).
"""

import argparse
import importlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from models.survival.dataset import (
    DURATION_COLUMN, DURATION_UNIT, EVENT_COLUMN, FEATURES, customer_keys, read_telco, split, survival_frame,
    validate_feature_columns,
)
from models.survival.predict import conditional_survival, load_model
from models.survival.train import SurvivalModel, output_outside_repo

CLV_VERSION = "clv_v1"
DEFAULT_HORIZON_MONTHS = 12
DEFAULT_DISCOUNT_RATE = 0.10
REVENUE_COLUMN = "Monthly Charge"
AMOUNT_UNIT = "source"
TOP_FRACTION = 0.20
REFERENCE_COLUMN = "CLTV"
OUTPUT_COLUMNS = ["customer_key", "tenure_months", "monthly_revenue", "horizon_months", "horizon_unit",
                  "discount_rate_annual", "margin_rate", "revenue_clv", "margin_clv", "amount_unit", "clv_version",
                  "model_version", "data_origin", "model_sha256", "unavailable_reason"]
EVALUATION_NOTE = "CLTV : estimation IBM, référence de cohérence, pas une vérité ; données synthétiques"


def _validate_parameters(horizon_months, discount_rate, margin_rate) -> None:
    if isinstance(horizon_months, bool) or not isinstance(horizon_months, (int, np.integer)) or horizon_months < 1:
        raise ValueError("horizon_months doit être un entier supérieur ou égal à 1.")
    if not discount_rate >= 0:
        raise ValueError("discount_rate doit être positif ou nul.")
    if margin_rate is not None and not 0 < margin_rate <= 1:
        raise ValueError("margin_rate doit être dans ]0, 1].")


def estimate_clv(telco: pd.DataFrame, model: SurvivalModel, metadata: dict,
                 horizon_months: int = DEFAULT_HORIZON_MONTHS, discount_rate: float = DEFAULT_DISCOUNT_RATE,
                 margin_rate: float | None = None) -> pd.DataFrame:
    """Une ligne par client : CLV de revenu (et de marge si ``margin_rate``), traçabilité et motif.

    ``telco`` : colonnes ``telco_clean`` (sans ``CLTV``) ; ``metadata`` : manifeste du modèle T12.
    Lève ``ValueError`` pour un paramètre invalide ou une entrée qui contient ``CLTV``.
    """
    _validate_parameters(horizon_months, discount_rate, margin_rate)
    if REFERENCE_COLUMN in telco.columns:
        raise ValueError("La CLTV ne sert jamais d'entrée : retirer la colonne CLTV.")
    validate_feature_columns(telco)
    if DURATION_COLUMN not in telco.columns:
        raise ValueError(f"Entrée : colonne {DURATION_COLUMN!r} manquante.")
    frame = telco.reset_index(drop=True)
    tenure = pd.to_numeric(frame[DURATION_COLUMN], errors="coerce").astype("float64")
    revenue = pd.to_numeric(frame[REVENUE_COLUMN], errors="coerce").astype("float64")

    reason = pd.Series(pd.NA, index=frame.index, dtype="string")
    reason[tenure.isna() | (tenure < 0)] = "invalid_tenure"
    reason[reason.isna() & frame[FEATURES].isna().all(axis=1)] = "no_features"
    if EVENT_COLUMN in frame.columns:
        churned = pd.to_numeric(frame[EVENT_COLUMN], errors="coerce").eq(1)
        reason[reason.isna() & churned] = "already_churned"
    reason[reason.isna() & (revenue.isna() | (revenue < 0))] = "invalid_revenue"
    reason[reason.isna() & (tenure + horizon_months > model.max_training_duration)] = "horizon_beyond_follow_up"

    revenue_clv = np.full(len(frame), np.nan)
    scored = reason.isna().to_numpy()
    if scored.any():
        months = np.arange(1, horizon_months + 1)
        discount = (1.0 + discount_rate) ** (-months / 12)
        survival = conditional_survival(model, frame.loc[scored], tenure[scored].to_numpy(), months)
        revenue_clv[scored] = revenue[scored].to_numpy() * (survival @ discount)

    output = pd.DataFrame({"customer_key": customer_keys(frame).to_numpy(), "tenure_months": tenure,
                           "monthly_revenue": revenue})
    output["horizon_months"] = int(horizon_months)
    output["horizon_unit"] = DURATION_UNIT
    output["discount_rate_annual"] = float(discount_rate)
    output["margin_rate"] = np.nan if margin_rate is None else float(margin_rate)
    output["revenue_clv"] = revenue_clv
    output["margin_clv"] = np.nan if margin_rate is None else revenue_clv * margin_rate
    output["amount_unit"] = AMOUNT_UNIT
    output["clv_version"] = CLV_VERSION
    output["model_version"] = metadata["model_version"]
    output["data_origin"] = metadata["data_origin"]
    output["model_sha256"] = metadata["model_sha256"]
    output["unavailable_reason"] = reason
    return output[OUTPUT_COLUMNS]


def _top_keys(compared: pd.DataFrame, column: str, k: int) -> set:
    ordered = compared.sort_values([column, "customer_key"], ascending=[False, True])
    return set(ordered["customer_key"].head(k))


def evaluate_against_cltv(telco: pd.DataFrame, clv: pd.DataFrame, validation: pd.DataFrame) -> dict:
    """Compare ``revenue_clv`` à la CLTV d'IBM sur la seule partition test de T12.

    ``telco`` : entrée de ``estimate_clv`` (pour reconstruire la partition test, graine 42) ;
    ``clv`` : sortie de ``estimate_clv`` ; ``validation`` : ``telco_validation.csv`` (colonne CLTV).
    Renvoie le rapport : effectifs, exclusions par motif, Spearman et recouvrement des 20 % du haut.
    """
    if REFERENCE_COLUMN not in validation.columns:
        raise ValueError("Validation : colonne CLTV manquante.")
    test_keys = split(survival_frame(telco))["test"]["customer_key"].astype("string")
    reference = pd.DataFrame({"customer_key": customer_keys(validation).to_numpy(),
                              "cltv": pd.to_numeric(validation[REFERENCE_COLUMN], errors="coerce").to_numpy()})
    if not reference["customer_key"].str.startswith("telco:").all():
        raise ValueError("Validation : seules les clés Telco sont comparées (aucune jointure entre sources).")
    estimates = clv.assign(customer_key=clv["customer_key"].astype("string")).set_index("customer_key")
    missing = ~test_keys.isin(estimates.index)
    if missing.any():
        raise ValueError(f"CLV absente pour {int(missing.sum())} clients de la partition test.")

    rows = estimates.loc[test_keys.to_numpy(), ["revenue_clv", "unavailable_reason"]].reset_index()
    rows["cltv"] = rows["customer_key"].map(reference.set_index("customer_key")["cltv"])
    without_clv = rows["revenue_clv"].isna()
    cltv_missing = ~without_clv & rows["cltv"].isna()
    exclusions = {str(name): int(count) for name, count in
                  rows.loc[without_clv, "unavailable_reason"].value_counts().sort_index().items()}
    exclusions["cltv_missing"] = int(cltv_missing.sum())
    compared = rows.loc[~without_clv & ~cltv_missing]

    spearman = top_overlap = None
    if len(compared) >= 2:
        coefficient = np.corrcoef(compared["revenue_clv"].rank(method="average"),
                                  compared["cltv"].rank(method="average"))[0, 1]
        spearman = None if np.isnan(coefficient) else float(coefficient)
    if len(compared):
        k = math.ceil(TOP_FRACTION * len(compared))
        top_overlap = len(_top_keys(compared, "revenue_clv", k) & _top_keys(compared, "cltv", k)) / k

    first = clv.iloc[0] if len(clv) else None
    margin = None if first is None or pd.isna(first["margin_rate"]) else float(first["margin_rate"])
    return {
        "clv_version": CLV_VERSION,
        "data_origin": None if first is None else str(first["data_origin"]),
        "parameters": {
            "horizon_months": None if first is None else int(first["horizon_months"]),
            "discount_rate_annual": None if first is None else float(first["discount_rate_annual"]),
            "margin_rate": margin,
        },
        "model_version": None if first is None else str(first["model_version"]),
        "rows_test": int(len(rows)),
        "rows_compared": int(len(compared)),
        "exclusions": exclusions,
        "spearman": spearman,
        "top_20_overlap": top_overlap,
        "note": EVALUATION_NOTE,
    }


def read_validation(path: Path) -> pd.DataFrame:
    """Lit ``telco_validation.csv`` (identifiants en texte)."""
    return pd.read_csv(path, dtype={"customer_key": str, "Customer ID": str})


def run_clv(telco_path: Path, model_dir: Path, output_path: Path, horizon_months: int = DEFAULT_HORIZON_MONTHS,
            discount_rate: float = DEFAULT_DISCOUNT_RATE, margin_rate: float | None = None,
            validation_path: Path | None = None, evaluation_path: Path | None = None) -> pd.DataFrame:
    """Chaîne complète : modèle T12 vérifié, CLV en Parquet, évaluation JSON facultative (hors dépôt)."""
    if (validation_path is None) != (evaluation_path is None):
        raise ValueError("Fournir --validation et --evaluation ensemble, ou aucun des deux.")
    outputs = [output_outside_repo(output_path)]
    if evaluation_path is not None:
        outputs.append(output_outside_repo(evaluation_path))
    if any(path.exists() for path in outputs):
        raise ValueError("Choisir de nouveaux fichiers de sortie.")
    _validate_parameters(horizon_months, discount_rate, margin_rate)
    model, metadata = load_model(model_dir)
    telco = read_telco(telco_path)
    clv = estimate_clv(telco, model, metadata, horizon_months, discount_rate, margin_rate)
    report = None
    if validation_path is not None:
        report = evaluate_against_cltv(telco, clv, read_validation(validation_path))
    clv.to_parquet(outputs[0], index=False)
    if report is not None:
        outputs[1].write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return clv


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telco", type=Path, required=True, help="Clients (colonnes telco_clean, sans CLTV).")
    parser.add_argument("--model-dir", type=Path, required=True, help="Dossier du modèle de survie T12.")
    parser.add_argument("--output", type=Path, required=True, help="CLV en Parquet, hors du dépôt.")
    parser.add_argument("--horizon-months", type=int, default=DEFAULT_HORIZON_MONTHS)
    parser.add_argument("--discount-rate", type=float, default=DEFAULT_DISCOUNT_RATE, help="Taux annuel.")
    parser.add_argument("--margin-rate", type=float, help="Taux de marge dans ]0, 1] ; sans lui, margin_clv nulle.")
    parser.add_argument("--validation", type=Path, help="telco_validation.csv (CLTV de référence).")
    parser.add_argument("--evaluation", type=Path, help="Rapport JSON de comparaison à la CLTV.")
    args = parser.parse_args()
    # Sous ``python -m``, ce module s'appelle ``__main__`` : passer par le module importable,
    # comme ``models.survival.train``, pour que le pickle du modèle soit relu.
    canonical = importlib.import_module("models.clv.telco")
    try:
        canonical.run_clv(args.telco, args.model_dir, args.output, args.horizon_months, args.discount_rate,
                          args.margin_rate, args.validation, args.evaluation)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
