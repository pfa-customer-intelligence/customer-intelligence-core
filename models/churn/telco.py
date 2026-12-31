"""Vérification du parcours Telco (première chaîne XGBoost/SHAP du cahier des charges).

Le cahier des charges prévoit une première chaîne de churn sur Telco, puis KKBox. Ce
module **vérifie** ce que l'export Telco unique (T01) peut réellement supporter. Le modèle
est entraîné par ``telco_train.py`` (T32), sur ces mêmes limites :

- `Satisfaction Score` est une enquête de fin de trimestre : elle peut être connue
  après le départ du client et constitue un risque de fuite (T01 le signale déjà) ;
- `Churn` vaut 0 pour les clients arrivés dans le trimestre (454 clients, T01) ;
- il n'existe qu'un seul trimestre, sans date de référence par client ni historique
  daté : pas de partition chronologique honnête ni de fenêtre d'observation datée.

La survie (T12) reste possible : l'ancienneté `Tenure in Months` donne la durée et les
clients restés sont censurés à droite, avec une troncature à gauche (seuls les clients
présents dans le trimestre figurent). La CLV (T13) est possible si `Monthly Charge` et
`Tenure in Months` sont disponibles, avec la survie T12 ; la valeur reste synthétique.

La fonction `telco_assessment` reçoit le dictionnaire des colonnes Telco (T01) et
renvoie ce que l'extrait peut supporter, colonne par colonne, sans invention.
"""

from dataclasses import asdict, dataclass

#: Colonnes de `telco_clean` (T01, 43 colonnes) marquées comme fuites possibles de la cible.
LEAKAGE_COLUMNS = {
    "Satisfaction Score": "enquête de fin de trimestre, possible influence du départ",
}
#: Colonnes interdites côté modèle Telco (mises de côté dans telco_validation.csv par T01).
EXCLUDED_COLUMNS = {
    "Churn": "cible",
    "Customer Status": "fuite de cible (séparée par T01)",
    "Churn Reason": "fuite de cible (séparée par T01)",
    "Churn Category": "fuite de cible (séparée par T01)",
    "Churn Score": "score de score de churn (fuite)",
    "CLTV": "estimation IBM, pas une mesure",
}
#: Seuil de couverture d'un trimestre pour une partition chronologique crédible.
MIN_QUARTERS_FOR_TEMPORAL_SPLIT = 2


@dataclass(frozen=True)
class TelcoAssessment:
    """Ce que l'extrait Telco unique peut et ne peut pas supporter, sans chiffres inventés."""

    source: str
    rows: int
    columns: int
    quarters: int
    supports_xgboost_baseline: bool
    supports_temporal_validation: bool
    supports_feast_historical: bool
    supports_survival: bool
    supports_clv: bool
    leakage_columns: dict
    excluded_columns: dict
    reasons: tuple

    def to_dict(self):
        return asdict(self)


def telco_assessment(columns, rows=True, quarters=1):
    """Évalue l'extrait Telco : colonnes disponibles, fuites, limites de l'extrait trimestriel.

    ``columns`` : itérable des noms de colonnes de ``telco_clean`` (T01).
    ``quarters`` : nombre de trimestres couverts par l'extrait (1 pour l'export T01).
    """
    available = set(columns)
    leakage = {name: reason for name, reason in LEAKAGE_COLUMNS.items() if name in available}
    excluded = {name: reason for name, reason in EXCLUDED_COLUMNS.items() if name in available}
    temporal = quarters >= MIN_QUARTERS_FOR_TEMPORAL_SPLIT
    reasons = []
    if not temporal:
        reasons.append("un seul trimestre : pas de partition chronologique train/validation/test")
    if leakage:
        reasons.append("Satisfaction Score : enquête de fin de trimestre, fuite possible")
    if not rows:
        reasons.append("aucune date de référence par client ni historique daté")
    reasons.append("Feast historique non applicable : aucune date de référence par client")
    reasons.append("survie possible : ancienneté « Tenure in Months » et censure à droite des clients restés ; "
                   "troncature à gauche, seuls les clients présents dans le trimestre figurent")
    clv = {"Monthly Charge", "Tenure in Months"} <= available
    if clv:
        reasons.append("CLV possible (T13) : Monthly Charge et survie T12 ; valeur synthétique")
    else:
        reasons.append("CLV impossible : Monthly Charge ou Tenure in Months absent")
    return TelcoAssessment(
        source="telco",
        rows=int(rows) if isinstance(rows, (int, bool)) else 0,
        columns=len(available),
        quarters=int(quarters),
        supports_xgboost_baseline=bool(rows) and "Churn" in available,
        supports_temporal_validation=temporal,
        supports_feast_historical=False,
        supports_survival=True,
        supports_clv=clv,
        leakage_columns=leakage,
        excluded_columns=excluded,
        reasons=tuple(reasons),
    )
