"""Préparation des labels de churn KKBox à partir des entrées documentées (T02/T06).

Règle officielle de la compétition WSDM KKBox Churn Prediction — *un membre est churner
s'il n'a pas de nouvel abonnement valide dans les 30 jours après l'expiration de son
abonnement courant*. La cible publiée ``train_v2.csv`` (``is_churn``) couvre les membres
dont l'abonnement **expire en mars 2017** ; ``train.csv`` couvre février 2017. La
compétition évalue avril 2017 à partir des mêmes tables.

Le label est donc défini **par expiration dans un mois cible**, pas par « dernier
abonnement connu » :

1. on retient les transactions dont ``membership_expire_date`` tombe dans le mois cible
   et ``is_cancel = 0`` (une résiliation annulée n'est pas un churn : le membre peut
   changer d'offre) ;
2. le label vaut 1 (churn) s'il n'existe aucune transaction postérieure à l'expiration
   dans les 30 jours qui renouvelle vers une date plus lointaine ;
3. le label n'est **connu** que si les transactions observées couvrent la fin de la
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
    stamps = values.dt.strftime("%Y-%m")
    return stamps.isin(set(months))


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

    # Éligibilité : expiration dans un mois cible, non annulée, transaction antérieure au mois.
    targets = frame.loc[
        _month_mask(frame["membership_expire_date"], target_months) & frame["is_cancel"].eq(0)
    ].copy()
    # Une ligne par membre : la dernière expiration ciblée (la plus lointaine).
    targets = targets.sort_values(["msno", "membership_expire_date", "transaction_date"])
    targets = targets.groupby("msno", as_index=False).tail(1)
    targets = targets.set_index("msno")

    by_member = frame.groupby("msno")
    rows = []
    for msno, target in targets.iterrows():
        expires = pd.Timestamp(target["membership_expire_date"])
        known_at = expires + pd.Timedelta(days=RENEWAL_WINDOW_DAYS)
        prediction = expires - pd.Timedelta(days=PREDICTION_LEAD_DAYS)
        member = by_member.get_group(msno)
        window = member.loc[
            member["transaction_date"].gt(expires) & member["transaction_date"].le(known_at)
        ]
        renewal = window.loc[
            window["is_cancel"].eq(0) & window["membership_expire_date"].gt(expires)
        ]
        complete = known_at <= observed_through
        rows.append({
            "customer_key": f"kkbox:{msno}",
            "prediction_at": prediction.tz_localize("UTC"),
            "expires_at": expires.tz_localize("UTC"),
            "label_known_at": known_at.tz_localize("UTC") if complete else pd.NaT,
            "is_churn": (0 if len(renewal) else 1) if complete else pd.NA,
        })
    labels = pd.DataFrame(rows, columns=LABEL_FIELDS)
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
