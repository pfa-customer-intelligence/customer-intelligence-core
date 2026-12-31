"""Préparation des labels de churn KKBox à partir des entrées documentées (T02/T06).

Règle officielle de la compétition WSDM KKBox Churn Prediction — *un membre est churner
s'il n'a pas de nouvel abonnement valide dans les 30 jours après l'expiration de son
abonnement courant*. La cible publiée ``train_v2.csv`` (``is_churn``) couvre les membres
dont l'abonnement **expire en mars 2017** ; ``train.csv`` couvre février 2017. La
compétition évalue avril 2017 à partir des mêmes tables.

Le label est donc défini **par expiration dans un mois cible**, pas par « dernier
abonnement connu » :

1. seules les transactions ``is_cancel = 0`` comptent (une transaction de résiliation
   ne fixe ni l'expiration ciblée ni un renouvellement) ;
2. l'expiration ciblée ``expires_at`` est la dernière ``membership_expire_date`` des
   transactions datées au plus tard à ``prediction_at`` (veille de l'expiration) : c'est
   l'expiration connue au moment de la décision. Le membre n'entre dans la cohorte que
   si cette expiration tombe dans le mois cible. Un renouvellement anticipé (daté avant
   ``prediction_at``) repousse donc l'expiration connue et peut sortir le membre du mois ;
   si plusieurs expirations du mois cible remplissent la condition, la plus lointaine
   est retenue (une ligne par membre) ;
3. un renouvellement est une transaction datée **après** ``prediction_at`` et au plus
   tard à ``expires_at + 30 jours``, avec une expiration plus lointaine que
   ``expires_at`` : une transaction datée du jour même de l'expiration compte ;
4. le label vaut 1 (churn) sans renouvellement, 0 sinon ;
5. le label n'est **connu** que si les transactions observées couvrent la fin de la
   fenêtre de 30 jours après expiration.

**Suivi incomplet.** L'export T02 (``churn_comp_refresh`` : ``transactions_v2`` jusqu'au
2017-03-31, ``user_logs_v2`` limité à mars 2017, ``LABEL_CUTOFF`` non fixée) ne couvre
pas les 30 jours après les expirations de mars 2017 (fin avril). Les labels recalculés
sont alors ``label_known_at = NaT`` et ``is_churn`` manquant : la couverture de
l'export est mesurée et rapportée (``coverage``), sans fabriquer de valeur.

Le script ``prepare`` écrit un fichier de labels séparé, au contrat T11 :

| Champ | Sens |
| --- | --- |
| ``customer_key`` | ``kkbox:<msno>`` |
| ``prediction_at`` | Date de référence : jour de fin d'observation (veille de l'expiration) |
| ``expires_at`` | Expiration de l'abonnement ciblé |
| ``label_known_at`` | ``expires_at + 30 jours`` (fin de la fenêtre de renouvellement), ``NaT`` si le suivi est incomplet |
| ``is_churn`` | 1 churn, 0 renouvelé, ``NA`` si le suivi est incomplet |

Le fichier produit ne contient que les labels **connus** à la date de connaissance
fournie : c'est le filtrage qui rend ``label_known_at`` exploitable par T11.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

#: Fenêtre officielle de renouvellement après expiration (jours).
RENEWAL_WINDOW_DAYS = 30
#: Veille de l'expiration : date de référence de la prédiction.
PREDICTION_LEAD_DAYS = 1
#: Mois de la cible publiée ``train_v2`` (expiration en mars 2017).
DEFAULT_TARGET_MONTHS = ("2017-03",)
LABEL_FIELDS = ["customer_key", "prediction_at", "expires_at", "label_known_at", "is_churn"]
REQUIRED_COLUMNS = {"msno", "transaction_date", "membership_expire_date", "is_cancel"}


def _datetime(series: pd.Series, name: str) -> pd.Series:
    values = pd.to_datetime(series, errors="coerce")
    if values.isna().any():
        raise ValueError(f"{name} : date illisible.")
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        values = values.dt.tz_convert("UTC").dt.tz_localize(None)
    return values.dt.normalize()


def _month_mask(values: pd.Series, months) -> pd.Series:
    wanted = [int(month[:4]) * 12 + int(month[5:7]) for month in months]
    return (values.dt.year * 12 + values.dt.month).isin(wanted)


def prepare_labels(
    transactions: pd.DataFrame,
    target_months=DEFAULT_TARGET_MONTHS,
    train_labels: pd.DataFrame | None = None,
    coverage_through: pd.Timestamp | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Calcule les labels datés des membres dont l'abonnement expire dans les mois cibles.

    ``transactions`` : ``msno``, ``transaction_date``, ``membership_expire_date``,
    ``is_cancel`` (tables ``transactions_clean`` T02). ``train_labels`` (``msno``,
    ``is_churn``) : la cible publiée, utilisée comme contrôle, jamais comme entrée.
    ``coverage_through`` : dernier jour couvert par les transactions observées ; par
    défaut la date maximale de transaction. Un label n'est **connu** que si
    ``expires_at + 30 jours <= coverage_through``.

    Retourne ``(labels, rapport)``. ``labels`` respecte ``LABEL_FIELDS`` ; les lignes
    non connues portent ``label_known_at = NaT`` et ``is_churn`` manquant.
    """
    missing = sorted(REQUIRED_COLUMNS - set(transactions.columns))
    if missing:
        raise ValueError(f"Transactions : colonnes manquantes {missing}.")
    if transactions.empty:
        raise ValueError("Transactions vides : aucun label possible.")
    frame = transactions.loc[:, sorted(REQUIRED_COLUMNS)].copy()
    frame["transaction_date"] = _datetime(frame["transaction_date"], "transaction_date")
    frame["membership_expire_date"] = _datetime(frame["membership_expire_date"], "membership_expire_date")
    frame["is_cancel"] = pd.to_numeric(frame["is_cancel"], errors="coerce")
    if frame["is_cancel"].notna().sum() != len(frame) or not frame["is_cancel"].isin([0, 1]).all():
        raise ValueError("is_cancel doit valoir 0 ou 1 sur chaque ligne.")
    frame = frame.sort_values(["msno", "transaction_date", "membership_expire_date"], kind="mergesort")

    observed_through = (
        pd.Timestamp(coverage_through).normalize() if coverage_through is not None
        else frame["transaction_date"].max().normalize()
    )
    if observed_through.tzinfo is not None:
        observed_through = observed_through.tz_convert("UTC").tz_localize(None)

    active = frame.loc[frame["is_cancel"].eq(0), ["msno", "transaction_date", "membership_expire_date"]]
    lead = pd.Timedelta(days=PREDICTION_LEAD_DAYS)
    window = pd.Timedelta(days=RENEWAL_WINDOW_DAYS)

    # Expirations candidates du mois cible ; chacune n'est retenue que si elle est la
    # dernière expiration connue à sa propre date de prédiction (veille de l'expiration).
    candidates = active.loc[_month_mask(active["membership_expire_date"], target_months),
                            ["msno", "membership_expire_date"]].drop_duplicates()
    candidates = candidates.rename(columns={"membership_expire_date": "expires_at"})
    candidates["prediction_at"] = candidates["expires_at"] - lead
    known = candidates.merge(active, on="msno")
    known = known.loc[known["transaction_date"].le(known["prediction_at"])]
    latest = known.groupby(["msno", "expires_at"], as_index=False)["membership_expire_date"].max()
    targets = latest.loc[latest["membership_expire_date"].eq(latest["expires_at"]), ["msno", "expires_at"]]
    targets = targets.sort_values(["msno", "expires_at"]).groupby("msno", as_index=False).tail(1)
    targets["prediction_at"] = targets["expires_at"] - lead
    targets["known_at"] = targets["expires_at"] + window

    # Renouvellement : transaction non annulée après la prédiction, au plus tard 30 jours
    # après l'expiration, vers une expiration plus lointaine.
    follow = targets.merge(active, on="msno")
    renewed = follow.loc[
        follow["transaction_date"].gt(follow["prediction_at"])
        & follow["transaction_date"].le(follow["known_at"])
        & follow["membership_expire_date"].gt(follow["expires_at"]),
        "msno",
    ]
    targets = targets.sort_values("msno").reset_index(drop=True)
    complete = targets["known_at"].le(observed_through)
    churn = (~targets["msno"].isin(set(renewed))).astype("int8")
    rows = pd.DataFrame({
        "customer_key": "kkbox:" + targets["msno"].astype(str),
        "prediction_at": targets["prediction_at"].dt.tz_localize("UTC"),
        "expires_at": targets["expires_at"].dt.tz_localize("UTC"),
        "label_known_at": targets["known_at"].dt.tz_localize("UTC").where(complete),
        "is_churn": churn.astype("Int8").where(complete),
    })
    labels = rows.loc[:, LABEL_FIELDS].copy()
    labels["is_churn"] = labels["is_churn"].astype("Int8")

    report = coverage_report(labels, frame, observed_through, targets, target_months)
    if train_labels is not None and not train_labels.empty:
        report.update(_compare_with_train(labels, train_labels))
    return labels, report


def coverage_report(labels, transactions, observed_through, targets, target_months) -> dict:
    known = labels["label_known_at"].notna()
    expires = labels.loc[known, "is_churn"].astype("float64")
    return {
        "rule": "churn = 1 si aucun renouvellement valide (is_cancel = 0, expiration plus lointaine) "
                "dans les 30 jours après expiration",
        "renewal_window_days": RENEWAL_WINDOW_DAYS,
        "prediction_lead_days": PREDICTION_LEAD_DAYS,
        "target_months": list(target_months),
        "transactions_date_min": transactions["transaction_date"].min().isoformat(),
        "transactions_date_max": transactions["transaction_date"].max().isoformat(),
        "observed_through": observed_through.isoformat(),
        "eligible_expirations": int(len(labels)),
        "label_known": int(known.sum()),
        "label_unknown_incomplete_follow_up": int((~known).sum()),
        "label_known_fraction": float(known.mean()) if len(labels) else 0.0,
        "label_known_at_min": labels.loc[known, "label_known_at"].min().isoformat() if known.any() else None,
        "label_known_at_max": labels.loc[known, "label_known_at"].max().isoformat() if known.any() else None,
        "churn_prevalence_known": float(expires.mean()) if known.any() else None,
    }


def _compare_with_train(labels: pd.DataFrame, train_labels: pd.DataFrame) -> dict:
    missing = {"msno", "is_churn"} - set(train_labels.columns)
    if missing:
        raise ValueError(f"train_labels : colonnes manquantes {sorted(missing)}.")
    reference = train_labels.loc[:, ["msno", "is_churn"]].copy()
    reference["customer_key"] = "kkbox:" + reference["msno"].astype(str)
    compared = labels.merge(reference[["customer_key", "is_churn"]], on="customer_key",
                            how="outer", suffixes=("_calc", "_ref"), indicator=True)
    both = compared.loc[compared["_merge"].eq("both")]
    known = both["is_churn_calc"].notna()
    agreement = (
        both.loc[known, "is_churn_calc"].astype("float64")
        == both.loc[known, "is_churn_ref"].astype("float64")
    )
    return {
        "train_rows": int(len(reference)),
        "eligible_rows_absent_from_train": int(compared["_merge"].eq("left_only").sum()),
        "train_rows_without_expiration_in_target_month": int(compared["_merge"].eq("right_only").sum()),
        "compared_with_train": int(known.sum()),
        "agreement_with_train": float(agreement.mean()) if known.any() else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transactions", type=Path, required=True,
                        help="transactions_clean Parquet (T02) : msno, transaction_date, "
                             "membership_expire_date, is_cancel.")
    parser.add_argument("--train-labels", type=Path, help="train_clean Parquet (T02), contrôle uniquement.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--coverage-through", type=pd.Timestamp,
                        help="Dernier jour couvert par les transactions (défaut : max transaction_date).")
    parser.add_argument("--target-month", action="append", dest="target_months",
                        help="Mois cible AAAA-MM (défaut 2017-03, cible de train_v2).")
    parser.add_argument("--only-known", action="store_true",
                        help="N'écrire que les labels connus (label_known_at renseigné).")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    output = args.output.resolve()
    if output.is_relative_to(repo):
        parser.error("Les labels contiennent des clés clients : sortie hors du dépôt.")
    if output.exists():
        parser.error("Choisir un nouveau fichier de sortie.")
    transactions = pd.read_parquet(args.transactions)
    train_labels = pd.read_parquet(args.train_labels) if args.train_labels else None
    labels, report = prepare_labels(
        transactions, target_months=args.target_months or DEFAULT_TARGET_MONTHS,
        train_labels=train_labels, coverage_through=args.coverage_through,
    )
    if args.only_known:
        labels = labels.loc[labels["label_known_at"].notna()].reset_index(drop=True)
    labels.to_parquet(output, index=False)
    if args.report:
        args.report.resolve().write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
