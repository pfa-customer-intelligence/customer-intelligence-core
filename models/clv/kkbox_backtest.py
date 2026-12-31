"""CLV KKBox comparée aux montants réellement payés, à une date passée. **Aucun réajustement.**

Le module se place à ``as_of`` comme ``models/survival/kkbox_landmark.py`` : mêmes membres, partition
test, transactions antérieures seulement. La CLV est celle de ``models/clv/kkbox.py``, sans changement.

Définitions fixées avant le premier calcul (T34) :

* **revenu réel** : somme de ``actual_amount_paid`` des transactions non annulées (``is_cancel = 0``) datées
  de ``as_of`` à ``end`` inclus, actualisée au même taux que la CLV, soit ``1,10^(-jours / 360)`` puisque le
  mois m de la CLV est encaissé au jour 30 m ;
* **doublons** : deux lignes identiques sur toutes les colonnes sont un seul paiement enregistré deux fois,
  comptées une fois. Plusieurs paiements différents le même jour sont gardés : rien ne montre qu'un seul est
  réel. Deux variantes mesurent l'effet de ce choix (toutes les lignes ; dernière ligne de chaque jour) ;
* **abonnement de plusieurs mois** : le montant compte en entier à sa date de paiement. La CLV, elle, étale un
  revenu mensuel ; l'écart est montré à part pour les formules de plus de 31 jours ;
* **aucun paiement** sur la période : revenu réel nul, le membre reste dans la mesure ;
* **membres sans CLV** : écartés de la comparaison et comptés par motif.

Références : revenu mensuel × 12, et une constante égale au revenu réel moyen des membres mesurés. Cette
constante utilise le résultat à prédire : c'est la meilleure constante possible pour l'erreur quadratique.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.survival.dataset import split
from models.survival.kkbox import _dates
from models.survival.kkbox_predict import load_model
from models.survival.kkbox_train import MEMBER_COLUMNS, sample_members, survival_frame
from models.survival.train import output_outside_repo

from .kkbox import DAYS_PER_MONTH, estimate_clv
from .telco import DEFAULT_DISCOUNT_RATE, DEFAULT_HORIZON_MONTHS, TOP_FRACTION

LONG_PLAN_DAYS = 31
PAYMENT_RULES = ("identical_once", "all_rows", "last_of_day")


def realized_revenue(transactions: pd.DataFrame, as_of, end, rule: str = "identical_once",
                     discount_rate: float = DEFAULT_DISCOUNT_RATE) -> tuple[pd.Series, dict]:
    """Montant actualisé payé par membre de ``as_of`` à ``end`` inclus, et le compte des paiements répétés."""
    if rule not in PAYMENT_RULES:
        raise ValueError(f"Règle inconnue : {rule}.")
    as_of, end = pd.Timestamp(as_of).normalize(), pd.Timestamp(end).normalize()
    date = _dates(transactions["transaction_date"])
    paid = transactions.loc[pd.to_numeric(transactions["is_cancel"], errors="coerce").eq(0) & date.between(as_of, end)]
    paid = paid.assign(transaction_date=date.loc[paid.index], membership_expire_date=_dates(paid["membership_expire_date"]))
    amount = pd.to_numeric(paid["actual_amount_paid"], errors="coerce").astype("float64")
    if amount.isna().any() or amount.lt(0).any():
        raise ValueError("Montant payé manquant ou négatif.")
    paid = paid.assign(actual_amount_paid=amount)
    identical, same_day = paid.duplicated(), paid.duplicated(["msno", "transaction_date"], keep=False)
    counts = {"payments": int(len(paid)), "amount": float(amount.sum()), "identical_rows": int(identical.sum()),
              "identical_rows_amount": float(amount[identical].sum()),
              "same_day_rows": int(same_day.sum()), "same_day_members": int(paid.loc[same_day, "msno"].nunique())}
    if rule == "identical_once":
        paid = paid.loc[~identical]
    elif rule == "last_of_day":
        order = ["msno", "transaction_date", "membership_expire_date", "payment_plan_days", "actual_amount_paid"]
        paid = paid.sort_values(order, kind="stable").drop_duplicates(["msno", "transaction_date"], keep="last")
    days = (paid["transaction_date"] - as_of).dt.days
    value = paid["actual_amount_paid"] * (1 + discount_rate) ** (-days / (12 * DAYS_PER_MONTH))
    return value.groupby("kkbox:" + paid["msno"].astype(str)).sum(), counts


def top_overlap(predicted: pd.Series, actual: pd.Series, fraction: float = TOP_FRACTION) -> float:
    """Part des ``fraction`` meilleurs réels retrouvée en tête de la prédiction ; à égalité, ordre des clés."""
    size = int(np.ceil(len(actual) * fraction))
    first = lambda values: set(values.sort_index().sort_values(ascending=False, kind="stable").index[:size])
    return len(first(predicted) & first(actual)) / size


def metrics(predicted: pd.Series, actual: pd.Series) -> dict:
    error = predicted - actual
    varies = predicted.nunique() > 1 and actual.nunique() > 1
    return {"members": int(len(actual)), "predicted_mean": float(predicted.mean()), "actual_mean": float(actual.mean()),
            "bias_mean": float(error.mean()), "bias_total_ratio": float(predicted.sum() / actual.sum() - 1),
            "mae": float(error.abs().mean()), "rmse": float(np.sqrt((error ** 2).mean())),
            "spearman": float(predicted.corr(actual, method="spearman")) if varies else None,
            "top_20_overlap": top_overlap(predicted, actual) if varies else None}


def calibration(predicted: pd.Series, actual: pd.Series, groups: int = 10) -> list[dict]:
    """Moyennes prédite et réelle par tranche de prédiction croissante, de même effectif."""
    order = predicted.sort_index().sort_values(kind="stable").index
    return [{"group": number, "members": int(len(keys)), "predicted_mean": float(predicted[keys].mean()),
             "actual_mean": float(actual[keys].mean()), "without_payment": float(actual[keys].eq(0).mean())}
            for number, keys in enumerate(np.array_split(order, groups), 1)]


def backtest(transactions: pd.DataFrame, members: pd.DataFrame, model, metadata: dict, as_of, end, test_keys) -> dict:
    """Rapport complet. ``transactions`` : tout l'historique des membres ; ``test_keys`` : partition test."""
    as_of, end = pd.Timestamp(as_of).normalize(), pd.Timestamp(end).normalize()
    if end > pd.Timestamp(metadata["coverage_through"]):
        raise ValueError("La période dépasse la couverture des transactions.")
    transactions = transactions.loc[("kkbox:" + transactions["msno"].astype(str)).isin(set(test_keys))]
    before = transactions.loc[_dates(transactions["transaction_date"]).lt(as_of)]
    clv = estimate_clv(before, members, model, metadata, as_of)[0].set_index("customer_key")
    scored = clv.loc[clv["revenue_clv"].notna()]
    paid = {rule: realized_revenue(transactions, as_of, end, rule) for rule in PAYMENT_RULES}
    actual = {rule: values.reindex(scored.index).fillna(0.0) for rule, (values, _) in paid.items()}
    main, simple = actual["identical_once"], scored["monthly_revenue"] * DEFAULT_HORIZON_MONTHS
    constant = pd.Series(main.mean(), index=scored.index)
    kept = before.loc[pd.to_numeric(before["is_cancel"], errors="coerce").eq(0)]
    # Même départage que ``monthly_revenue`` : la formule retenue est celle qui donne le revenu mensuel.
    plan = (kept.assign(transaction_date=_dates(kept["transaction_date"]),
                        membership_expire_date=_dates(kept["membership_expire_date"]))
            .sort_values(["transaction_date", "membership_expire_date", "payment_plan_days", "actual_amount_paid"],
                         kind="stable").drop_duplicates("msno", keep="last"))
    plan = pd.Series(plan["payment_plan_days"].to_numpy(dtype="float64"), index="kkbox:" + plan["msno"].astype(str))
    long_plan = plan.reindex(scored.index).gt(LONG_PLAN_DAYS)
    draws = np.random.default_rng(42).integers(0, len(main), (1000, len(main)))
    gain = ((simple - main).abs() - (scored["revenue_clv"] - main).abs()).to_numpy()
    in_scope = transactions.loc[("kkbox:" + transactions["msno"].astype(str)).isin(scored.index)]
    return {
        "as_of": as_of.date().isoformat(), "end": end.date().isoformat(), "partition": "test",
        "model_version": metadata["model_version"], "model_sha256": metadata["model_sha256"],
        "discount_rate_annual": DEFAULT_DISCOUNT_RATE,
        "members_before_as_of": int(len(clv)), "members_scored": int(len(scored)),
        "members_without_clv": {str(k): int(v) for k, v in clv["unavailable_reason"].value_counts().items()},
        "members_without_payment": int(main.eq(0).sum()),
        "payments": realized_revenue(in_scope, as_of, end)[1],
        "results": {"clv": metrics(scored["revenue_clv"], main), "monthly_revenue_x12": metrics(simple, main),
                    "constant_mean": metrics(constant, main)},
        "mae_gain_over_x12_95": [float(q) for q in np.quantile(gain[draws].mean(axis=1), [0.025, 0.975])],
        "calibration": calibration(scored["revenue_clv"], main),
        "payment_rules": {rule: metrics(scored["revenue_clv"], values) for rule, values in actual.items()},
        "by_plan": {name: {"clv": metrics(scored.loc[mask, "revenue_clv"], main[mask]),
                           "monthly_revenue_x12": metrics(simple[mask], main[mask])}
                    for name, mask in (("up_to_31_days", ~long_plan), ("over_31_days", long_plan)) if mask.any()},
    }


def read_history(transactions_path: Path, members_path: Path, size: int, seed: int):
    """Échantillon d'entraînement avec toutes les colonnes : une ligne n'est un doublon que si tout est identique."""
    import duckdb

    with duckdb.connect() as connection:
        connection.execute("SET memory_limit='3GB'; SET threads=4")
        population = connection.execute("SELECT DISTINCT msno FROM read_parquet(?) WHERE is_cancel = 0",
                                        [str(transactions_path)]).fetchnumpy()["msno"]
        connection.register("kept", pd.DataFrame({"msno": sample_members(population, size, seed)}))
        transactions = connection.execute("SELECT * FROM read_parquet(?) SEMI JOIN kept USING (msno)",
                                          [str(transactions_path)]).df()
        members = connection.execute(f"SELECT {', '.join(MEMBER_COLUMNS)} FROM read_parquet(?) SEMI JOIN kept "
                                     "USING (msno)", [str(members_path)]).df()
    return transactions, members


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("transactions", "members", "model-dir", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--as-of", type=pd.Timestamp, required=True)
    parser.add_argument("--end", type=pd.Timestamp, required=True, help="Dernier jour de paiement compté.")
    args = parser.parse_args()
    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir un nouveau fichier.")
    model, metadata = load_model(args.model_dir)
    transactions, members = read_history(args.transactions, args.members, metadata["sample"]["size"],
                                         metadata["sample"]["seed"])
    frame, _ = survival_frame(transactions, members, metadata["coverage_through"])
    report = backtest(transactions, members, model, metadata, args.as_of, args.end, split(frame)["test"]["customer_key"])
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report["results"], indent=2))


if __name__ == "__main__":
    main()
