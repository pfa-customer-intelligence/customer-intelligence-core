"""CLV KKBox à une date ``as_of`` : revenu mensuel × survie conditionnelle sur 12 mois de 30 jours.

Revenu : parmi les transactions non annulées (``is_cancel = 0``) datées au plus tard à ``as_of``, la
dernière de chaque membre (tri par ``transaction_date`` puis ``membership_expire_date``) donne

    monthly_revenue = actual_amount_paid × 30 / payment_plan_days

CLV, pour un membre d'ancienneté T (jours depuis l'inscription) et m = 1..12 :

    revenue_clv = monthly_revenue × Σ S(T + 30 m) / S(T) × (1 + r)^(-m/12)

avec la survie ``kkbox_survival_v1`` et r = 10 % par an. Le revenu est supposé constant et encaissé en fin
de mois. L'unité monétaire est celle de la source (``amount_unit = source``), non déclarée par T02. Aucun
coût n'existe dans la source : ``margin_clv`` reste nulle.

Une CLV non calculable reste **nulle**, avec un motif, par ordre de priorité :

| Motif | Condition |
| --- | --- |
| ``no_current_subscription`` | la dernière expiration connue précède ``as_of`` |
| ``invalid_tenure`` | inscription inconnue, ou postérieure à ``as_of`` |
| ``departed_before`` | un départ a déjà été observé : la survie estime le premier départ, pas le suivant |
| ``invalid_revenue`` | ``payment_plan_days`` manquant ou ≤ 0, ou montant manquant ou négatif (revenu nul) |
| ``horizon_beyond_follow_up`` | T + 360 jours dépasse la durée maximale vue à l'apprentissage |

Les membres sans transaction retenue (seulement des annulations ou des transactions postérieures à
``as_of``) sont écartés et comptés.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.survival.kkbox import _dates
from models.survival.kkbox_predict import BLOCK_SIZE, blocks, conditional_survival, load_model, member_state
from models.survival.train import output_outside_repo

from .telco import AMOUNT_UNIT, CLV_VERSION, DEFAULT_DISCOUNT_RATE, DEFAULT_HORIZON_MONTHS

REQUIRED_COLUMNS = ["msno", "transaction_date", "membership_expire_date", "is_cancel", "actual_amount_paid",
                    "payment_plan_days"]
DAYS_PER_MONTH = 30
OUTPUT_COLUMNS = ["customer_key", "as_of", "last_transaction_at", "tenure_days", "monthly_revenue", "horizon_months",
                  "discount_rate_annual", "revenue_clv", "margin_clv", "amount_unit", "clv_version", "model_version",
                  "data_origin", "model_sha256", "unavailable_reason"]


def monthly_revenue(transactions: pd.DataFrame, as_of: pd.Timestamp | None = None) -> tuple[pd.DataFrame, dict]:
    """Une ligne par membre retenu (revenu mensuel, nul s'il est invalide) et le rapport chiffré.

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
    # À dates égales, l'ordre des valeurs départage : le résultat ne dépend pas de l'ordre des lignes.
    last = (kept.sort_values(["transaction_date", "membership_expire_date", "payment_plan_days", "actual_amount_paid"],
                             kind="stable")
            .drop_duplicates("msno", keep="last").sort_values("msno").reset_index(drop=True))
    amount = pd.to_numeric(last["actual_amount_paid"], errors="coerce").astype("float64")
    days = pd.to_numeric(last["payment_plan_days"], errors="coerce").astype("float64")
    invalid = days.isna() | (days <= 0) | amount.isna() | (amount < 0)
    output = pd.DataFrame({
        "customer_key": "kkbox:" + last["msno"],
        "as_of": reference,
        "last_transaction_at": last["transaction_date"],
        "monthly_revenue": np.where(invalid, np.nan, amount * DAYS_PER_MONTH / days.where(~invalid, 1.0)),
    })
    report = {
        "as_of": reference.date().isoformat(),
        "members_retained": int(len(output)),
        "members_with_revenue": int((~invalid).sum()),
        "invalid_revenue": int(invalid.sum()),
        "members_discarded": int(frame["msno"].nunique() - len(output)),
    }
    return output, report


def estimate_clv(transactions: pd.DataFrame, members: pd.DataFrame, model, metadata: dict, as_of,
                 horizon_months: int = DEFAULT_HORIZON_MONTHS,
                 discount_rate: float = DEFAULT_DISCOUNT_RATE) -> tuple[pd.DataFrame, dict]:
    """Une ligne par membre avec une transaction non annulée avant ``as_of`` : CLV ou motif."""
    as_of = pd.Timestamp(as_of).normalize()
    revenue, report = monthly_revenue(transactions, as_of)
    # Même ordre de lignes que ``revenue`` : une ligne par membre des deux côtés.
    state = revenue[["customer_key"]].merge(member_state(transactions, members, as_of), on="customer_key", how="left",
                                            validate="one_to_one")
    tenure, reason = state["tenure_days"], state["unavailable_reason"].copy()
    reason[reason.isna() & revenue["monthly_revenue"].isna()] = "invalid_revenue"
    reason[reason.isna() & (tenure + horizon_months * DAYS_PER_MONTH > model.max_training_duration)] = \
        "horizon_beyond_follow_up"
    scored = reason.isna().to_numpy()
    clv = np.full(len(revenue), np.nan)
    if scored.any():
        months = np.arange(1, horizon_months + 1)
        survival = conditional_survival(model, state.loc[scored], tenure[scored].to_numpy(), months * DAYS_PER_MONTH)
        clv[scored] = revenue.loc[scored, "monthly_revenue"].to_numpy() * (
            survival @ (1.0 + discount_rate) ** (-months / 12))
    output = revenue.assign(tenure_days=tenure, horizon_months=int(horizon_months),
                            discount_rate_annual=float(discount_rate), revenue_clv=clv, margin_clv=np.nan,
                            amount_unit=AMOUNT_UNIT, clv_version=CLV_VERSION, model_version=metadata["model_version"],
                            data_origin=metadata["data_origin"], model_sha256=metadata["model_sha256"],
                            unavailable_reason=reason)
    return output[OUTPUT_COLUMNS], report


def distribution(clv: pd.DataFrame) -> dict:
    """Effectifs par motif et distribution des CLV calculées."""
    known = clv["revenue_clv"].dropna()
    return {"members": int(len(clv)), "computed": int(len(known)),
            "reasons": {str(name): int(count) for name, count in clv["unavailable_reason"].value_counts().items()},
            "sum": float(known.sum()), "mean": float(known.mean()) if len(known) else None,
            "quantiles": {str(q): float(known.quantile(q)) for q in (0.05, 0.25, 0.5, 0.75, 0.95)} if len(known) else {},
            "zero_revenue": int(known.eq(0).sum())}


def run_clv(transactions_path: Path, members_path: Path, model_dir: Path, output_path: Path, report_path: Path, as_of,
            customers_path: Path | None = None, size: int = BLOCK_SIZE) -> pd.DataFrame:
    outputs = [output_outside_repo(output_path), output_outside_repo(report_path)]
    if any(path.exists() for path in outputs):
        raise ValueError("Choisir de nouveaux fichiers de sortie.")
    model, metadata = load_model(model_dir)
    parts = [estimate_clv(transactions, members, model, metadata, as_of)[0]
             for transactions, members in blocks(transactions_path, members_path, pd.Timestamp(as_of).normalize(),
                                                 customers_path, size)]
    if not parts:
        raise ValueError("Aucun membre avec une transaction avant la date demandée.")
    clv = pd.concat(parts, ignore_index=True)
    report = {"as_of": pd.Timestamp(as_of).date().isoformat(), "clv_version": CLV_VERSION,
              "horizon_months": DEFAULT_HORIZON_MONTHS, "days_per_month": DAYS_PER_MONTH,
              "discount_rate_annual": DEFAULT_DISCOUNT_RATE, "model_version": metadata["model_version"],
              "data_origin": metadata["data_origin"], **distribution(clv)}
    clv.to_parquet(outputs[0], index=False)
    outputs[1].write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return clv


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("transactions", "members", "model-dir", "output", "report"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--as-of", type=pd.Timestamp, required=True,
                        help="Seules les transactions datées avant ce jour sont lues.")
    parser.add_argument("--customers", type=Path, help="Parquet avec customer_key : se limiter à ces membres.")
    args = parser.parse_args()
    try:
        run_clv(args.transactions, args.members, args.model_dir, args.output, args.report, args.as_of, args.customers)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
