"""Contrat proposé T14 — défaut de paiement AmEx v1.

Le contrat est décrit dans ``docs/contracts/amex-default-v1.md`` (contrat proposé,
à valider par l'équipe). Ces constantes fixent le périmètre, les clés, les variables
et le protocole de découpage pour rendre T14 reproductible sans confondre le défaut
AmEx avec un churn.
"""

SOURCE = "amex"
KEY_PREFIX = "amex:"
FEATURE_VERSION = "amex_default_features_v1"
LABEL_VERSION = "amex_default_label_v1"
DECISION_VERSION = "amex_default_decision_v1"

#: La cible AmEx est un défaut de paiement dans les 120 jours après le dernier relevé.
TARGET_HORIZON_DAYS = 120
TARGET_DESCRIPTION = "défaut de paiement dans les 120 jours suivant le dernier relevé (pas un churn)"

SEED = 42
SPLIT_FRACTIONS = {"train": 0.6, "validation": 0.2, "test": 0.2}
PARTITIONS = ("train", "validation", "test")

ID_COLUMNS = ("source", "is_synthetic", "customer_ID", "S_2")
LABEL_COLUMNS = ("source", "customer_ID", "target")

CATEGORICAL_FEATURES = (
    "D_63", "D_64", "D_66", "D_68", "B_30", "B_38",
    "D_114", "D_116", "D_117", "D_120", "D_126",
)

#: Les 188 variables du relevé Silver, dans l'ordre du schéma T03.
FEATURES = (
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

NUMERIC_FEATURES = tuple(name for name in FEATURES if name not in CATEGORICAL_FEATURES)
#: Variables effectivement consommées par le modèle : dernier relevé + ancienneté en relevés.
MODEL_FEATURES = ("n_statements", *FEATURES)
NUMERIC_MODEL_FEATURES = ("n_statements", *NUMERIC_FEATURES)
STATEMENT_COLUMNS = (*ID_COLUMNS, *FEATURES)
DATASET_COLUMNS = ("customer_key", "prediction_at", "n_statements", "partition", "target", *FEATURES)

#: Empreintes de l'export Silver T03 de référence (hors dépôt).
EXPECTED_SILVER = {
    "statements.parquet": {
        "sha256": "3c4947f76fc7f723e3388a763dab66440fb704c0ac4474f4dc3af255efb1bc36",
        "bytes": 4_553_423_921,
        "rows": 5_531_451,
        "columns": 192,
    },
    "labels.parquet": {
        "sha256": "4c2181320ae4fc6bee34f4de260b3af9bfb9e1a5157dcc58297e085136e82b8e",
        "bytes": 15_754_181,
        "rows": 458_913,
        "columns": 3,
    },
}
