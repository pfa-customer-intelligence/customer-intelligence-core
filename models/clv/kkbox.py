"""Revenu mensuel KKBox à une date ``as_of``. **Aucune CLV n'est calculée.**

Règle du revenu : parmi les transactions non annulées (``is_cancel = 0``) datées au plus
tard à ``as_of``, la dernière de chaque membre (tri par ``transaction_date`` puis
``membership_expire_date``) donne

    monthly_revenue = actual_amount_paid × 30 / payment_plan_days

dans l'unité monétaire de la source (``amount_unit = source``), non déclarée par T02.

``revenue_clv`` et ``margin_clv`` restent **nulles** avec un motif :

| Motif | Condition |
| --- | --- |
| ``invalid_revenue`` | ``payment_plan_days`` manquant ou ≤ 0, ou montant manquant ou négatif (revenu nul) |
| ``no_survival_model`` | aucun modèle de survie KKBox entraîné (rapport d'insuffisance T12) |

Les membres sans transaction retenue (seulement des annulations ou des transactions
postérieures à ``as_of``) sont écartés et comptés.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.survival.kkbox import _dates
from models.survival.train import output_outside_repo

from .telco import AMOUNT_UNIT, CLV_VERSION

REQUIRED_COLUMNS = ["msno", "transaction_date", "membership_expire_date", "is_cancel", "actual_amount_paid",
                    "payment_plan_days"]
DAYS_PER_MONTH = 30
DATA_ORIGIN = "observed"
OUTPUT_COLUMNS = ["customer_key", "as_of", "last_transaction_at", "monthly_revenue", "revenue_clv", "margin_clv",
                  "amount_unit", "data_origin", "clv_version", "unavailable_reason"]


def monthly_revenue(transactions: pd.DataFrame, as_of: pd.Timestamp | None = None) -> tuple[pd.DataFrame, dict]:
    """Une ligne par membre retenu (revenu mensuel, CLV nulle avec motif) et le rapport chiffré.

    ``transactions`` : colonnes ``REQUIRED_COLUMNS`` (``transactions_clean``, T02).
    ``as_of`` : date d'observation (défaut : dernière date de transaction), normalisée, sans fuseau.
    """
    missing = [name for name in REQUIRED_COLUMNS if name not in transactions.columns]
    if missing:
        raise ValueError(f"transactions : colonnes manquantes {missing}.")
    frame = transactions[REQUIRED_COLUMNS].copy()
    frame["msno"] = frame["msno"].astype(str)
    frame["transaction_date"] = _dates(frame["transaction_date"])
    frame["membership_expire_date"] = _dates(frame["membership_expire_date"])
    reference = (pd.Timestamp(as_of).normalize() if as_of is not None else frame["transaction_date"].max())
    if reference.tzinfo is not None:
        reference = reference.tz_convert("UTC").tz_localize(None)

    kept = frame.loc[pd.to_numeric(frame["is_cancel"], errors="coerce").eq(0)
                     & frame["transaction_date"].le(reference)]
    last = (kept.sort_values(["transaction_date", "membership_expire_date"], kind="stable")
            .drop_duplicates("msno", keep="last").sort_values("msno").reset_index(drop=True))
    amount = pd.to_numeric(last["actual_amount_paid"], errors="coerce").astype("float64")
    days = pd.to_numeric(last["payment_plan_days"], errors="coerce").astype("float64")
    invalid = days.isna() | (days <= 0) | amount.isna() | (amount < 0)

    output = pd.DataFrame({
        "customer_key": "kkbox:" + last["msno"],
        "as_of": reference,
        "last_transaction_at": last["transaction_date"],
        "monthly_revenue": np.where(invalid, np.nan, amount * DAYS_PER_MONTH / days.where(~invalid, 1.0)),
        "revenue_clv": np.nan,
        "margin_clv": np.nan,
        "amount_unit": AMOUNT_UNIT,
        "data_origin": DATA_ORIGIN,
        "clv_version": CLV_VERSION,
        "unavailable_reason": pd.Series(np.where(invalid, "invalid_revenue", "no_survival_model"), dtype="string"),
    })[OUTPUT_COLUMNS]
    report = {
        "as_of": reference.date().isoformat(),
        "members_retained": int(len(output)),
        "members_with_revenue": int((~invalid).sum()),
        "invalid_revenue": int(invalid.sum()),
        "members_discarded": int(frame["msno"].nunique() - len(output)),
    }
    return output, report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transactions", type=Path, required=True, help="transactions_clean Parquet (T02).")
    parser.add_argument("--as-of", type=pd.Timestamp)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        outputs = [output_outside_repo(args.output), output_outside_repo(args.report)]
        if any(path.exists() for path in outputs):
            raise ValueError("Choisir de nouveaux fichiers de sortie.")
        transactions = pd.read_parquet(args.transactions, columns=REQUIRED_COLUMNS)
        revenue, report = monthly_revenue(transactions, args.as_of)
    except ValueError as error:
        parser.error(str(error))
    revenue.to_parquet(outputs[0], index=False)
    outputs[1].write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
