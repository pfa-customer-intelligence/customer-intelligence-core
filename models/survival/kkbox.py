"""Durées, événements et censure KKBox, avec un rapport chiffré. **N'entraîne rien.**

Population : membres ayant au moins une transaction non annulée. Origine : inscription
``registration_init_time`` (``members``). Les membres sans date d'inscription sont
écartés et comptés, jamais complétés.

**Événement** : premier départ selon la règle de ``models/churn/labels.py`` (aucun
renouvellement non annulé dans les 30 jours après l'expiration). La règle est appliquée
mois d'expiration par mois d'expiration, avec ``prepare_labels`` lui-même.

**Censure** : un départ n'est observable que si la fenêtre de 30 jours est couverte, soit
une expiration au plus tard à ``fin de couverture - 30 jours``. Un membre sans départ
observable est censuré à cette date.

Durée en jours, de l'inscription au départ (expiration non renouvelée) ou à la censure.
Les durées négatives (inscription après la date de fin) sont écartées et comptées.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

from models.churn.labels import RENEWAL_WINDOW_DAYS, prepare_labels

DURATION_UNIT = "days"
OUTPUT_COLUMNS = ["customer_key", "registration_at", "end_at", "duration_days", "event"]


def _dates(series: pd.Series) -> pd.Series:
    """Dates normalisées sans fuseau ; accepte aussi les entiers KKBox ``AAAAMMJJ``."""
    if pd.api.types.is_numeric_dtype(series):
        values = pd.to_datetime(series.astype("Int64").astype("string"), format="%Y%m%d", errors="coerce")
    else:
        values = pd.to_datetime(series, errors="coerce")
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        values = values.dt.tz_convert("UTC").dt.tz_localize(None)
    return values.dt.normalize()


def build_durations(transactions: pd.DataFrame, members: pd.DataFrame,
                    coverage_through: pd.Timestamp | None = None) -> tuple[pd.DataFrame, dict]:
    """Construit une ligne par membre retenu et le rapport d'insuffisance.

    ``transactions`` : ``msno``, ``transaction_date``, ``membership_expire_date``, ``is_cancel``.
    ``members`` : ``msno``, ``registration_init_time``.
    ``coverage_through`` : dernier jour couvert (défaut : dernière date de transaction).
    """
    if not {"msno", "registration_init_time"} <= set(members.columns):
        raise ValueError("members : msno et registration_init_time requis.")
    frame = transactions.copy()
    frame["transaction_date"] = _dates(frame["transaction_date"])
    frame["membership_expire_date"] = _dates(frame["membership_expire_date"])
    coverage = (pd.Timestamp(coverage_through).normalize() if coverage_through is not None
                else frame["transaction_date"].max())
    if coverage.tzinfo is not None:
        coverage = coverage.tz_convert("UTC").tz_localize(None)
    observable_until = coverage - pd.Timedelta(days=RENEWAL_WINDOW_DAYS)

    active = frame.loc[pd.to_numeric(frame["is_cancel"], errors="coerce").eq(0)]
    population = pd.Index(active["msno"].astype(str).unique(), name="msno")
    months = sorted(set(active.loc[active["membership_expire_date"].le(observable_until),
                                   "membership_expire_date"].dt.strftime("%Y-%m")))
    known = []
    # Un mois ne dépend que des membres qui ont une expiration ce mois-là.
    expiring = active["membership_expire_date"].dt.year * 12 + active["membership_expire_date"].dt.month
    for month in months:
        concerned = active.loc[expiring.eq(int(month[:4]) * 12 + int(month[5:7])), "msno"].unique()
        labels, _ = prepare_labels(frame.loc[frame["msno"].isin(concerned)], target_months=(month,),
                                   coverage_through=coverage)
        known.append(labels.loc[labels["label_known_at"].notna()])
    labels = pd.concat(known, ignore_index=True) if known else pd.DataFrame(columns=["customer_key", "expires_at",
                                                                                      "is_churn"])
    churned = labels.loc[labels["is_churn"].astype("float64").eq(1)].copy()
    churned["msno"] = churned["customer_key"].str.removeprefix("kkbox:")
    churned["expires_at"] = pd.to_datetime(churned["expires_at"]).dt.tz_localize(None)
    first_departure = churned.groupby("msno")["expires_at"].min()

    registration = members.assign(msno=members["msno"].astype(str)).drop_duplicates("msno").set_index("msno")
    registration = _dates(registration["registration_init_time"]).reindex(population)
    durations = pd.DataFrame({"msno": population, "registration_at": registration.to_numpy()})
    durations["event"] = durations["msno"].isin(first_departure.index).astype("int8")
    durations["end_at"] = durations["msno"].map(first_departure).fillna(observable_until)
    durations["duration_days"] = (durations["end_at"] - durations["registration_at"]).dt.days

    without_registration = durations["registration_at"].isna()
    negative = ~without_registration & durations["duration_days"].lt(0)
    retained = durations.loc[~without_registration & ~negative].copy()
    retained["customer_key"] = "kkbox:" + retained["msno"]
    retained["duration_days"] = retained["duration_days"].astype("int64")
    retained = retained[OUTPUT_COLUMNS].sort_values("customer_key").reset_index(drop=True)

    transaction_months = active["transaction_date"].dt.strftime("%Y-%m")
    report = {
        "source": "kkbox",
        "trains_model": False,
        "rule": "départ = aucun renouvellement non annulé dans les 30 jours après l'expiration "
                "(models/churn/labels.py)",
        "duration_unit": DURATION_UNIT,
        "coverage_through": coverage.date().isoformat(),
        "observable_expirations_through": observable_until.date().isoformat(),
        "members": int(len(population)),
        "members_without_registration_date": int(without_registration.sum()),
        "members_with_negative_duration": int(negative.sum()),
        "members_retained": int(len(retained)),
        "observable_events": int(retained["event"].sum()),
        "censored": int((retained["event"] == 0).sum()),
        "censored_fraction": float((retained["event"] == 0).mean()) if len(retained) else None,
        "months_covered": int(transaction_months.nunique()),
        "transactions_month_min": transaction_months.min() if len(active) else None,
        "transactions_month_max": transaction_months.max() if len(active) else None,
        "expiration_months_with_observable_departures": months,
    }
    return retained, report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transactions", type=Path, required=True, help="transactions_clean Parquet (T02).")
    parser.add_argument("--members", type=Path, required=True, help="members_clean Parquet (T02).")
    parser.add_argument("--coverage-through", type=pd.Timestamp)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    for path in (args.output, args.report):
        if path.resolve().is_relative_to(repo):
            parser.error("Sorties hors du dépôt (clés clients).")
    if args.output.exists():
        parser.error("Choisir un nouveau fichier de sortie.")
    transactions = pd.read_parquet(args.transactions, columns=["msno", "transaction_date",
                                                              "membership_expire_date", "is_cancel"])
    members = pd.read_parquet(args.members, columns=["msno", "registration_init_time"])
    durations, report = build_durations(transactions, members, args.coverage_through)
    durations.to_parquet(args.output.resolve(), index=False)
    args.report.resolve().write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
