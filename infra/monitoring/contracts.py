"""Contrats de surveillance T26 alignes sur les contrats publies du depot.

- Types de scores : memes ``kind``, unite et horizon que ``app_read.model_metrics``
  (``app/backend/app/model_metrics.py``), sans importer le backend.
- Variables par source : listes versionnees des contrats T10/T11 (KKBox),
  T14 (AmEx), T12 (Telco) et T15 (Banque TTRS). La copie locale est controlee
  par les tests contre les constantes du depot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

SOURCES = ("kkbox", "amex", "telco", "bank")
DATA_ORIGINS = ("observed", "synthetic", "replayed")
KEY_COLUMNS = ("customer_key", "prediction_at")

# Variables T11 / contrat kkbox-feast-v1 (kkbox_behavior_v1).
KKBOX_NUMERIC_FEATURES = (
    "transaction_count_30d",
    "paid_amount_30d",
    "listening_days_30d",
    "listening_seconds_30d",
)
KKBOX_CATEGORICAL_FEATURES: tuple[str, ...] = ()

# Variables T14 / contrat amex-default-v1 (amex_default_features_v1).
AMEX_CATEGORICAL_FEATURES = (
    "D_63", "D_64", "D_66", "D_68", "B_30", "B_38",
    "D_114", "D_116", "D_117", "D_120", "D_126",
)
AMEX_FEATURES = (
    "P_2", "D_39", "B_1", "B_2", "R_1", "S_3", "D_41", "B_3", "D_42", "D_43",
    "D_44", "B_4", "D_45", "B_5", "R_2", "D_46", "D_47", "D_48", "D_49", "B_6",
    "B_7", "B_8", "D_50", "D_51", "B_9", "R_3", "D_52", "P_3", "B_10", "D_53",
    "S_5", "B_11", "S_6", "D_54", "R_4", "S_7", "B_12", "S_8", "D_55", "D_56",
    "B_13", "R_5", "D_58", "S_9", "B_14", "D_59", "D_60", "D_61", "B_15", "S_11",
    "D_62", "D_63", "D_64", "D_65", "B_16", "B_17", "B_18", "B_19", "D_66", "B_20",
    "D_68", "S_12", "R_6", "S_13", "B_21", "D_69", "B_22", "D_70", "D_71", "D_72",
    "S_15", "B_23", "D_73", "P_4", "D_74", "D_75", "D_76", "B_24", "R_7", "D_77",
    "B_25", "B_26", "D_78", "D_79", "R_8", "R_9", "S_16", "D_80", "R_10", "R_11",
    "B_27", "D_81", "D_82", "S_17", "R_12", "B_28", "R_13", "D_83", "R_14", "R_15",
    "D_84", "R_16", "B_29", "B_30", "S_18", "D_86", "D_87", "R_17", "R_18", "D_88",
    "B_31", "S_19", "R_19", "B_32", "S_20", "R_20", "R_21", "B_33", "D_89", "R_22",
    "R_23", "D_91", "D_92", "D_93", "D_94", "R_24", "R_25", "D_96", "S_22", "S_23",
    "S_24", "S_25", "S_26", "D_102", "D_103", "D_104", "D_105", "D_106", "D_107",
    "B_36", "B_37", "R_26", "R_27", "B_38", "D_108", "D_109", "D_110", "D_111",
    "B_39", "D_112", "B_40", "S_27", "D_113", "D_114", "D_115", "D_116", "D_117",
    "D_118", "D_119", "D_120", "D_121", "D_122", "D_123", "D_124", "D_125", "D_126",
    "D_127", "D_128", "D_129", "B_41", "B_42", "D_130", "D_131", "D_132", "D_133",
    "R_28", "D_134", "D_135", "D_136", "D_137", "D_138", "D_139", "D_140", "D_141",
    "D_142", "D_143", "D_144", "D_145",
)
# Le contrat T14 expose FEATURES (188) puis MODEL_FEATURES = (n_statements, *FEATURES).
AMEX_NUMERIC_FEATURES = ("n_statements",) + tuple(
    name for name in AMEX_FEATURES if name not in AMEX_CATEGORICAL_FEATURES
)

# Variables T12 / contrat survival-v2 (survival_features_v2).
TELCO_NUMERIC_FEATURES = (
    "Age", "Avg Monthly GB Download", "Avg Monthly Long Distance Charges", "Dependents",
    "Device Protection Plan", "Internet Service", "Married", "Monthly Charge", "Multiple Lines",
    "Number of Dependents", "Online Backup", "Online Security",
    "Paperless Billing", "Partner", "Phone Service", "Population", "Premium Tech Support",
    "Senior Citizen", "Streaming Movies", "Streaming Music", "Streaming TV",
    "Under 30", "Unlimited Data",
)
TELCO_CATEGORICAL_FEATURES = (
    "Contract", "Gender", "Internet Type", "Payment Method",
)

# Variables T15 / contrat segmentation-v1 (bank_activity_v1), sortie de regle.
BANK_NUMERIC_FEATURES = (
    "recency_days", "operations_30d", "active_days_30d", "categories_30d", "history_days",
)
BANK_CATEGORICAL_FEATURES: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceContract:
    source: str
    feature_version: str
    numerical_features: tuple[str, ...]
    categorical_features: tuple[str, ...]
    numerical_domains: Mapping[str, tuple[float | None, float | None]] = field(default_factory=dict)

    @property
    def features(self) -> tuple[str, ...]:
        return self.numerical_features + self.categorical_features


SOURCE_CONTRACTS: dict[str, SourceContract] = {
    "kkbox": SourceContract(
        source="kkbox",
        feature_version="kkbox_behavior_v1",
        numerical_features=KKBOX_NUMERIC_FEATURES,
        categorical_features=KKBOX_CATEGORICAL_FEATURES,
        # Bornes explicitement publiees par le contrat kkbox-feast-v1 : une duree
        # en jours sur une fenetre de 30 jours reste dans [0, 30] ; les totaux
        # d'activite et de montants sont positifs ou nuls (0 = present sans activite).
        numerical_domains={
            "transaction_count_30d": (0.0, None),
            "paid_amount_30d": (0.0, None),
            "listening_days_30d": (0.0, 30.0),
            "listening_seconds_30d": (0.0, None),
        },
    ),
    "amex": SourceContract(
        source="amex",
        feature_version="amex_default_features_v1",
        numerical_features=AMEX_NUMERIC_FEATURES,
        categorical_features=AMEX_CATEGORICAL_FEATURES,
    ),
    "telco": SourceContract(
        source="telco",
        feature_version="survival_features_v2",
        numerical_features=TELCO_NUMERIC_FEATURES,
        categorical_features=TELCO_CATEGORICAL_FEATURES,
    ),
    "bank": SourceContract(
        source="bank",
        feature_version="bank_activity_v1",
        numerical_features=BANK_NUMERIC_FEATURES,
        categorical_features=BANK_CATEGORICAL_FEATURES,
    ),
}

# Le churn Telco (T32) ajoute l'anciennete aux variables de survie ; le croisement
# risque / valeur part de ce score.
TELCO_CHURN_CONTRACT = SourceContract(
    source="telco",
    feature_version="telco_churn_features_v1",
    numerical_features=(*TELCO_NUMERIC_FEATURES, "Tenure in Months"),
    categorical_features=TELCO_CATEGORICAL_FEATURES,
)
# La survie KKBox (T33) lit les variables connues a l'entree du membre, pas l'activite recente.
KKBOX_SURVIVAL_CONTRACT = SourceContract(
    source="kkbox",
    feature_version="kkbox_survival_features_v1",
    numerical_features=("age", "payment_plan_days", "plan_list_price", "actual_amount_paid"),
    categorical_features=("payment_method_id", "is_auto_renew", "city", "gender", "registered_via"),
)
# Le churn KKBox v2 (T37) : copie controlee de FEATURES_V2, pipelines/feast/feature_definitions.py.
KKBOX_V2_CATEGORICAL_FEATURES = (
    "plan_auto_renew", "payment_method_id", "cancelled_after_last_payment", "registered_via",
)
KKBOX_V2_NUMERIC_FEATURES = (
    *KKBOX_NUMERIC_FEATURES,
    "plan_days", "plan_list_price", "plan_paid_amount", "plan_discount", "plan_price_per_day",
    "transaction_count_total", "cancel_count_total", "churn_count_total", "days_since_last_transaction",
    "days_since_last_cancel", "auto_renew_share", "plan_change_count", "price_change_count",
    "days_since_registration", "days_since_first_transaction",
    "listening_days_7d", "listening_days_90d", "listening_seconds_7d", "listening_seconds_90d",
    "unique_tracks_7d", "unique_tracks_30d", "unique_tracks_90d",
    "completed_share_7d", "completed_share_30d", "completed_share_90d",
    "days_since_last_listening", "listening_days_change", "listening_seconds_change",
)
KKBOX_CHURN_V2_CONTRACT = SourceContract(
    source="kkbox",
    feature_version="kkbox_behavior_v2",
    numerical_features=KKBOX_V2_NUMERIC_FEATURES,
    categorical_features=KKBOX_V2_CATEGORICAL_FEATURES,
    # Bornes du contrat kkbox-feast-v2. La remise peut etre negative : aucune borne.
    numerical_domains={
        **{name: (0.0, None) for name in KKBOX_V2_NUMERIC_FEATURES if name != "plan_discount"},
        "listening_days_7d": (0.0, 7.0), "listening_days_30d": (0.0, 30.0), "listening_days_90d": (0.0, 90.0),
        "days_since_last_listening": (1.0, 90.0), "auto_renew_share": (0.0, 1.0),
        "completed_share_7d": (0.0, 1.0), "completed_share_30d": (0.0, 1.0), "completed_share_90d": (0.0, 1.0),
        "listening_days_change": (-30.0, 30.0), "listening_seconds_change": (-1.0, 1.0),
    },
)
# Le defaut AmEx v2 (T38) : mesures de chaque variable v1 sur tous les releves du client.
# Copie controlee des familles retenues dans models/default/configs/amex_default_v2.json.
AMEX_V2_MEASURES = ("last", "mean", "std", "min", "max", "first", "last_minus_mean", "last_minus_first")
AMEX_V2_HISTORY_FEATURES = ("n_statements", "days_covered", "mean_days_between", "last_days_between")
AMEX_V2_NUMERIC_FEATURES = (
    *AMEX_V2_HISTORY_FEATURES,
    *(f"{name}_{measure}" for name in AMEX_NUMERIC_FEATURES if name != "n_statements" for measure in AMEX_V2_MEASURES),
    *(f"{name}_distinct" for name in AMEX_CATEGORICAL_FEATURES),
)
AMEX_V2_CATEGORICAL_FEATURES = tuple(f"{name}_last" for name in AMEX_CATEGORICAL_FEATURES)
AMEX_DEFAULT_V2_CONTRACT = SourceContract(
    source="amex",
    feature_version="amex_default_features_v2",
    numerical_features=AMEX_V2_NUMERIC_FEATURES,
    categorical_features=AMEX_V2_CATEGORICAL_FEATURES,
    # De 1 a 13 releves par client ; durees, ecarts types et nombres de valeurs jamais negatifs.
    numerical_domains={
        **{name: (0.0, None) for name in AMEX_V2_NUMERIC_FEATURES if name.endswith(("_std", "_distinct")) or name in AMEX_V2_HISTORY_FEATURES},
        "n_statements": (1.0, 13.0),
    },
)
#: Autres versions de variables acceptees pour un score ; choisies par le ``feature_version`` du lot.
VERSIONED_FEATURE_CONTRACTS: dict[tuple[str, str, str], SourceContract] = {
    ("kkbox", kind, KKBOX_CHURN_V2_CONTRACT.feature_version): KKBOX_CHURN_V2_CONTRACT
    for kind in ("churn_probability", "risk_value_segment")
} | {("amex", "default_probability", AMEX_DEFAULT_V2_CONTRACT.feature_version): AMEX_DEFAULT_V2_CONTRACT}
#: Scores dont les variables different de celles de leur source.
SCORE_FEATURE_CONTRACTS: dict[tuple[str, str], SourceContract] = {
    ("telco", "churn_probability"): TELCO_CHURN_CONTRACT,
    ("telco", "risk_value_segment"): TELCO_CHURN_CONTRACT,
    **{("kkbox", kind): KKBOX_SURVIVAL_CONTRACT for kind in ("survival_3m", "survival_6m", "survival_12m")},
}

#: Segments publies par T15 pour la source bancaire (contrat segmentation-v1).
BANK_SEGMENTS = ("frequent", "occasional", "no_recent_activity", "no_history")


@dataclass(frozen=True)
class ScoreContract:
    kind: str
    sources: tuple[str, ...]
    unit: str
    value_type: str  # probability | numeric | categorical
    horizons: Mapping[str, str | None]
    horizon_days: Mapping[str, int]
    minimum: float | None = None
    maximum: float | None = None
    evaluation: str = "binary"  # binary | regression | multiclass
    label_aliases: tuple[str, ...] = ()
    allowed_categories: Mapping[str, tuple[str, ...] | None] = field(default_factory=dict)


# Memes correspondances que MODEL_KINDS dans app/backend/app/model_metrics.py.
SCORE_KINDS: dict[str, ScoreContract] = {
    "churn_probability": ScoreContract(
        kind="churn_probability", sources=("kkbox", "telco"), unit="ratio", value_type="probability",
        horizons={"kkbox": "30 jours après expiration", "telco": "trimestre observé"},
        horizon_days={"kkbox": 30, "telco": 90},
        minimum=0.0, maximum=1.0, evaluation="binary",
        label_aliases=("is_churn", "Churn", "observed_outcome"),
    ),
    "default_probability": ScoreContract(
        kind="default_probability", sources=("amex",), unit="ratio", value_type="probability",
        horizons={"amex": "120 jours"}, horizon_days={"amex": 120},
        minimum=0.0, maximum=1.0, evaluation="binary",
        label_aliases=("target", "observed_outcome"),
    ),
    "survival_3m": ScoreContract(
        kind="survival_3m", sources=("telco", "kkbox"), unit="ratio", value_type="probability",
        horizons={"telco": "3 mois", "kkbox": "90 jours"}, horizon_days={"telco": 90, "kkbox": 90},
        minimum=0.0, maximum=1.0, evaluation="binary",
        label_aliases=("is_churn", "Churn", "observed_outcome"),
    ),
    "survival_6m": ScoreContract(
        kind="survival_6m", sources=("telco", "kkbox"), unit="ratio", value_type="probability",
        horizons={"telco": "6 mois", "kkbox": "180 jours"}, horizon_days={"telco": 180, "kkbox": 180},
        minimum=0.0, maximum=1.0, evaluation="binary",
        label_aliases=("is_churn", "Churn", "observed_outcome"),
    ),
    "survival_12m": ScoreContract(
        kind="survival_12m", sources=("telco", "kkbox"), unit="ratio", value_type="probability",
        horizons={"telco": "12 mois", "kkbox": "365 jours"}, horizon_days={"telco": 365, "kkbox": 365},
        minimum=0.0, maximum=1.0, evaluation="binary",
        label_aliases=("is_churn", "Churn", "observed_outcome"),
    ),
    # app_read.model_metrics publie horizon = None (ou "N mois" si horizon_months
    # est fourni par T13). Le contrat accepte donc un horizon mensuel optionnel,
    # resolu par lot puis compare entre reference et courant.
    "revenue_clv": ScoreContract(
        kind="revenue_clv", sources=("telco", "kkbox"), unit="source", value_type="numeric",
        horizons={"telco": None, "kkbox": None},
        horizon_days={"telco": 365, "kkbox": 365},
        minimum=0.0, evaluation="regression",
        label_aliases=("observed_outcome", "revenue_clv"),
    ),
    "margin_clv": ScoreContract(
        kind="margin_clv", sources=("telco", "kkbox"), unit="source", value_type="numeric",
        horizons={"telco": None, "kkbox": None},
        horizon_days={"telco": 365, "kkbox": 365},
        minimum=0.0, evaluation="regression",
        label_aliases=("observed_outcome", "margin_clv"),
    ),
    "monthly_revenue": ScoreContract(
        kind="monthly_revenue", sources=("telco", "kkbox"), unit="source", value_type="numeric",
        horizons={"telco": "1 mois", "kkbox": "1 mois"},
        horizon_days={"telco": 30, "kkbox": 30},
        minimum=0.0, evaluation="regression",
        label_aliases=("observed_outcome", "monthly_revenue"),
    ),
    "segment": ScoreContract(
        kind="segment", sources=("telco", "bank"), unit="catégorie", value_type="categorical",
        horizons={"telco": None, "bank": "30 jours"},
        horizon_days={"telco": 0, "bank": 30},
        evaluation="multiclass",
        label_aliases=("segment", "observed_outcome"),
        allowed_categories={"telco": None, "bank": BANK_SEGMENTS},
    ),
    "risk_value_segment": ScoreContract(
        kind="risk_value_segment", sources=("kkbox", "telco"), unit="catégorie", value_type="categorical",
        horizons={"kkbox": None, "telco": None}, horizon_days={"kkbox": 0, "telco": 0},
        evaluation="multiclass",
        label_aliases=("segment", "observed_outcome"),
        allowed_categories={"kkbox": None, "telco": None},
    ),
}


@dataclass(frozen=True)
class ResolvedScore:
    contract: ScoreContract
    source: str
    horizon: str | None
    horizon_days: int
    allowed_categories: tuple[str, ...] | None

    @property
    def kind(self) -> str:
        return self.contract.kind

    @property
    def unit(self) -> str:
        return self.contract.unit

    @property
    def value_type(self) -> str:
        return self.contract.value_type

    @property
    def evaluation(self) -> str:
        return self.contract.evaluation


def resolve_score(kind: str, source: str) -> ResolvedScore:
    from .errors import MonitoringInputError

    if kind not in SCORE_KINDS:
        raise MonitoringInputError(
            "type_score_inconnu",
            f"Type de score inconnu : {kind}. Valeurs acceptees : {', '.join(SCORE_KINDS)}.",
        )
    contract = SCORE_KINDS[kind]
    if source not in contract.sources:
        raise MonitoringInputError(
            "source_incompatible",
            f"Le score {kind} n'est pas compatible avec la source {source} "
            f"(sources autorisees : {', '.join(contract.sources)}).",
            details={"source": source, "score_kind": kind, "allowed_sources": list(contract.sources)},
        )
    return ResolvedScore(
        contract=contract,
        source=source,
        horizon=contract.horizons.get(source),
        horizon_days=int(contract.horizon_days.get(source, 0)),
        allowed_categories=contract.allowed_categories.get(source),
    )


def source_contract(source: str, score_kind: str | None = None, feature_version: str | None = None) -> SourceContract:
    """Variables d'une source, ou celles du score quand elles different (churn Telco), ou de la version du lot."""
    from .errors import MonitoringInputError

    if source not in SOURCE_CONTRACTS:
        raise MonitoringInputError(
            "source_inconnue",
            f"Source inconnue : {source}. Valeurs acceptees : {', '.join(SOURCES)}.",
        )
    default = SCORE_FEATURE_CONTRACTS.get((source, score_kind), SOURCE_CONTRACTS[source])
    return VERSIONED_FEATURE_CONTRACTS.get((source, score_kind, feature_version), default)
