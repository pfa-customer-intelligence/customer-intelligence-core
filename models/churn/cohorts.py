"""Labels KKBox par mois d'expiration, sur l'historique complet, avec la règle de ``labels.py``.

**Un appel de ``prepare_labels`` par mois.** La règle garde une ligne par membre : la dernière expiration
des mois cibles. Appelée sur plusieurs mois à la fois, elle ne garderait dans les premiers mois que les
membres sans expiration ultérieure, donc surtout ceux qui sont partis. Un appel par mois donne une ligne par
membre et par mois.

**Lecture restreinte, résultat identique.** Pour un mois, DuckDB ne lit que les transactions non annulées
des membres qui ont une expiration ce mois-là, avec une expiration au plus tôt le premier jour du mois et
une date au plus tard 30 jours après sa fin. Une expiration plus ancienne ne peut être ni la dernière
connue ni un renouvellement.

Sorties : ``labels.parquet`` (labels connus), ``requests.parquet`` (demandes de variables), ``rapport.json``
(effectifs par mois et contrôle avec les cibles publiées ``train`` et ``train_v2``, jamais utilisées en entrée).
"""

import argparse
import json
from pathlib import Path

import duckdb
import pandas as pd

from .labels import LABEL_FIELDS, RENEWAL_WINDOW_DAYS, prepare_labels


def month_transactions(connection, transactions: Path, month: str) -> pd.DataFrame:
    """Transactions utiles aux labels de ``month`` (AAAA-MM)."""
    first = f"DATE '{month}-01'"
    return connection.execute(
        f"""WITH valid AS (
                SELECT msno, transaction_date, membership_expire_date, is_cancel FROM read_parquet(?)
                WHERE is_cancel = 0 AND membership_expire_date >= {first}
                  AND transaction_date < {first} + INTERVAL 1 MONTH + INTERVAL {RENEWAL_WINDOW_DAYS + 1} DAY)
            SELECT * FROM valid WHERE msno IN (
                SELECT msno FROM valid WHERE membership_expire_date < {first} + INTERVAL 1 MONTH)""",
        [str(transactions)]).df()


def control(connection, transactions: Path, month: str, coverage: pd.Timestamp, target: Path) -> dict:
    """Accord entre les labels recalculés de ``month`` et une cible publiée."""
    _, report = prepare_labels(month_transactions(connection, transactions, month), target_months=(month,),
                               train_labels=pd.read_parquet(target), coverage_through=coverage)
    names = ("train_rows", "eligible_expirations", "label_known", "label_unknown_incomplete_follow_up",
             "eligible_rows_absent_from_train", "train_rows_without_expiration_in_target_month", "compared_with_train",
             "agreement_with_train")
    return {name: report[name] for name in names}


def build(transactions: Path, months, coverage: pd.Timestamp, output: Path, controls=()) -> dict:
    """Écrit labels et demandes pour ``months`` ; ``controls`` : couples (mois, cible publiée)."""
    connection = duckdb.connect()
    connection.execute("SET memory_limit='3GB'; SET threads=4")
    parts, report = [], {"coverage_through": coverage.date().isoformat(), "months": {}, "controls": {}}
    for month in months:
        labels, detail = prepare_labels(month_transactions(connection, transactions, month), target_months=(month,),
                                        coverage_through=coverage)
        known = labels.loc[labels["label_known_at"].notna()]
        report["months"][month] = {
            "eligible_expirations": detail["eligible_expirations"], "label_known": int(len(known)),
            "churn_count": int(known["is_churn"].sum()), "churn_prevalence": detail["churn_prevalence_known"]}
        parts.append(known)
    labels = pd.concat(parts, ignore_index=True)[LABEL_FIELDS]
    for month, target in controls:
        report["controls"][month] = control(connection, transactions, month, coverage, target)
    connection.close()
    output.mkdir(parents=True)
    labels.to_parquet(output / "labels.parquet", index=False)
    labels[["customer_key", "prediction_at"]].to_parquet(output / "requests.parquet", index=False)
    (output / "rapport.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--transactions", type=Path, required=True, help="transactions_clean Parquet (historique complet).")
    parser.add_argument("--target-month", action="append", dest="months", required=True, help="Mois d'expiration AAAA-MM.")
    parser.add_argument("--coverage-through", type=pd.Timestamp, required=True)
    parser.add_argument("--control", action="append", nargs=2, metavar=("MOIS", "PARQUET"), default=[],
                        help="Cible publiée d'un mois (contrôle seulement).")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("Les labels contiennent des clés clients : sortie hors du dépôt.")
    if output.exists():
        parser.error("Choisir un nouveau dossier.")
    print(json.dumps(build(args.transactions, args.months, args.coverage_through, output,
                           [(month, Path(path)) for month, path in args.control]), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
