"""Jeu de survie Telco : durée, événement, censure, variables ``survival_features_v2``.

Définitions (contrat ``docs/contracts/survival-v2.md``) :

- **durée** : ``Tenure in Months`` (ancienneté en mois à la fin du trimestre observé) ;
- **événement** : ``Churn = 1``, départ pendant le trimestre ;
- **censure à droite** : tous les autres clients, à leur ancienneté, y compris les clients
  arrivés dans le trimestre (``Churn = 0`` pour eux aussi, T01) ;
- **entrée retardée** (troncature à gauche) : ``max(Tenure in Months - 3, 0)``. Hypothèse : la
  fenêtre d'observation dure 3 mois. Un client de 40 mois n'est suivi que du mois 37 au mois 40 ;
  il n'est pas compté à risque avant, car l'extrait ne montre pas ceux qui sont partis plus tôt.

Les variables sont une liste explicite et versionnée. Sont exclus : identifiants et
localisation, colonnes de fuite de ``models.churn.telco``, cumuls qui encodent
l'ancienneté (un total facturé grandit avec la durée elle-même) et ``Offer``, dont chaque
modalité correspond à une plage d'ancienneté (v2 ; la v1 l'utilisait à tort).

Telco ne couvre qu'un trimestre : aucune partition chronologique n'est possible. Le
découpage est aléatoire 60/20/20, stratifié sur ``Churn``, graine 42 ; c'est une limite
documentée, pas une validation temporelle.
"""

from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from models.churn.telco import EXCLUDED_COLUMNS, LEAKAGE_COLUMNS

SOURCE = "telco"
#: Telco est un jeu fictif (IBM) : l'origine est imposée par la source.
DATA_ORIGIN = "synthetic"
FEATURE_VERSION = "survival_features_v2"
DURATION_COLUMN = "Tenure in Months"
EVENT_COLUMN = "Churn"
DURATION_UNIT = "months"
#: Fenêtre d'observation (hypothèse) : Telco décrit un seul trimestre.
OBSERVATION_WINDOW_MONTHS = 3
#: Horizons de prédiction et d'évaluation, en mois.
HORIZONS_MONTHS = (3, 6, 12)
SEED = 42
#: Dimensions de l'export T01 (dataset Hugging Face N1ckser/telco-customer-churn).
REAL_TELCO = {"clients": 7043, "columns": 45, "churners": 1869}
SPLIT_FRACTIONS = {"train": 0.6, "validation": 0.2, "test": 0.2}

IDENTIFIER_COLUMNS = {
    "customer_key": "identifiant",
    "source": "identifiant",
    "Customer ID": "identifiant",
    "City": "localisation",
    "Zip Code": "localisation",
    "Latitude": "localisation",
    "Longitude": "localisation",
}
#: Cumuls depuis l'arrivée du client : ils croissent avec l'ancienneté, donc encodent la durée.
CUMULATIVE_COLUMNS = {
    "Total Charges": "cumul qui encode l'ancienneté",
    "Total Revenue": "cumul qui encode l'ancienneté",
    "Total Long Distance Charges": "cumul qui encode l'ancienneté",
    "Total Extra Data Charges": "cumul qui encode l'ancienneté",
    "Total Refunds": "cumul qui encode l'ancienneté",
    "Number of Referrals": "cumul qui encode l'ancienneté",
    "Referred a Friend": "cumul qui encode l'ancienneté",
}
#: Attributs dont les modalités découpent l'ancienneté en plages disjointes : connaître la
#: modalité revient à connaître la durée (vérifié sur les 7 043 clients Telco).
TENURE_ENCODING_COLUMNS = {
    "Offer": "révèle l'ancienneté : Offer E = 1 à 10 mois, D = 10 à 23, C = 24 à 39, B = 40 à 65, A = 66 à 72",
}
EXCLUDED_FROM_FEATURES = {
    **IDENTIFIER_COLUMNS,
    **{name: f"fuite : {reason}" for name, reason in LEAKAGE_COLUMNS.items()},
    **{name: f"exclue : {reason}" for name, reason in EXCLUDED_COLUMNS.items()},
    **CUMULATIVE_COLUMNS,
    **TENURE_ENCODING_COLUMNS,
    DURATION_COLUMN: "durée de survie",
}

NUMERIC_FEATURES = [
    "Age", "Avg Monthly GB Download", "Avg Monthly Long Distance Charges", "Dependents",
    "Device Protection Plan", "Internet Service", "Married", "Monthly Charge", "Multiple Lines",
    "Number of Dependents", "Online Backup", "Online Security",
    "Paperless Billing", "Partner", "Phone Service", "Population", "Premium Tech Support",
    "Senior Citizen", "Streaming Movies", "Streaming Music", "Streaming TV",
    "Under 30", "Unlimited Data",
]
CATEGORICAL_FEATURES = ["Contract", "Gender", "Internet Type", "Payment Method"]
#: Liste versionnée ``survival_features_v2`` : toute modification change ``FEATURE_VERSION``.
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES

if set(FEATURES) & set(EXCLUDED_FROM_FEATURES):
    raise RuntimeError("survival_features_v2 contient une colonne exclue.")


def read_telco(path: Path) -> pd.DataFrame:
    """Lit ``telco_clean`` en Parquet ou CSV (identifiants et code postal en texte)."""
    path = Path(path)
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    if path.suffix == ".csv":
        return pd.read_csv(path, dtype={"Customer ID": str, "Zip Code": str, "customer_key": str})
    raise ValueError("telco_clean doit être un fichier .parquet ou .csv.")


def verify_real_telco(frame: pd.DataFrame) -> None:
    """Contrôle bloquant avant tout entraînement : le fichier est le vrai export Telco (T01).

    Refuse le générateur des tests (identifiants ``…-SYNTH``) et tout fichier qui n'a pas
    7 043 clients distincts, 45 colonnes et 1 869 départs.
    """
    keys = customer_keys(frame)
    if keys.str.contains("SYNTH", regex=False).any():
        raise ValueError("telco_clean : identifiants SYNTH, fichier du générateur de tests et non l'export T01.")
    found = {"clients": len(frame), "columns": frame.shape[1],
             "churners": int(pd.to_numeric(frame[EVENT_COLUMN], errors="coerce").eq(1).sum())
             if EVENT_COLUMN in frame.columns else None}
    if found != REAL_TELCO:
        raise ValueError(f"telco_clean : attendu {REAL_TELCO}, obtenu {found}.")


def customer_keys(frame: pd.DataFrame) -> pd.Series:
    """Clé ``telco:<Customer ID>`` ; reprend ``customer_key`` s'il est déjà présent."""
    if "customer_key" in frame.columns:
        keys = frame["customer_key"].astype("string")
    elif "Customer ID" in frame.columns:
        keys = "telco:" + frame["Customer ID"].astype("string")
    else:
        raise ValueError("telco_clean : ni customer_key ni Customer ID.")
    if keys.isna().any():
        raise ValueError("telco_clean : clé client manquante.")
    if keys.duplicated().any():
        raise ValueError("telco_clean : clé client en double.")
    return keys


def validate_feature_columns(frame: pd.DataFrame) -> None:
    missing = [name for name in FEATURES if name not in frame.columns]
    if missing:
        raise ValueError(f"telco_clean : variables manquantes {missing}.")


def observation_entry(duration: pd.Series) -> pd.Series:
    """Ancienneté au début de la fenêtre observée : ``max(durée - 3, 0)``, en mois."""
    return (duration.astype("float64") - OBSERVATION_WINDOW_MONTHS).clip(lower=0.0)


def survival_frame(telco: pd.DataFrame) -> pd.DataFrame:
    """Construit une ligne par client : ``customer_key``, ``entry``, ``duration``, ``event``, variables.

    ``duration`` = ``Tenure in Months`` (mois, > 0) ; ``event`` = ``Churn`` (1 départ dans
    le trimestre, 0 censure à droite à l'ancienneté) ; ``entry`` = début du suivi. Les colonnes exclues ne sont jamais
    recopiées. Lève ``ValueError`` si la durée ou l'événement est invalide.
    """
    validate_feature_columns(telco)
    for name in (DURATION_COLUMN, EVENT_COLUMN):
        if name not in telco.columns:
            raise ValueError(f"telco_clean : colonne {name!r} manquante.")
    duration = pd.to_numeric(telco[DURATION_COLUMN], errors="coerce")
    if duration.isna().any() or (duration <= 0).any():
        raise ValueError("Tenure in Months doit être un nombre de mois strictement positif.")
    event = pd.to_numeric(telco[EVENT_COLUMN], errors="coerce")
    if event.isna().any() or not event.isin([0, 1]).all():
        raise ValueError("Churn doit valoir 0 ou 1 sur chaque ligne.")
    frame = pd.DataFrame({
        "customer_key": customer_keys(telco).to_numpy(),
        "entry": observation_entry(duration).to_numpy(),
        "duration": duration.astype("float64").to_numpy(),
        "event": event.astype("int8").to_numpy(),
    })
    for name in FEATURES:
        frame[name] = telco[name].to_numpy()
    return frame


def split(frame: pd.DataFrame, seed: int = SEED) -> dict[str, pd.DataFrame]:
    """Découpage aléatoire 60/20/20 stratifié sur l'événement (un seul trimestre Telco)."""
    if frame["event"].nunique() < 2 or frame["event"].value_counts().min() < 5:
        raise ValueError("Chaque classe de Churn doit compter au moins 5 clients pour stratifier.")
    train, rest = train_test_split(frame, train_size=SPLIT_FRACTIONS["train"], stratify=frame["event"],
                                   random_state=seed)
    validation, test = train_test_split(rest, test_size=0.5, stratify=rest["event"], random_state=seed)
    return {name: part.reset_index(drop=True) for name, part in
            (("train", train), ("validation", validation), ("test", test))}


def partition_counts(parts: dict[str, pd.DataFrame]) -> dict:
    """Effectifs, événements et part censurée par partition."""
    return {
        name: {
            "rows": int(len(part)),
            "events": int(part["event"].sum()),
            "censored": int((part["event"] == 0).sum()),
            "censored_fraction": float((part["event"] == 0).mean()) if len(part) else None,
        }
        for name, part in parts.items()
    }


def build_preprocessor(numeric_features=NUMERIC_FEATURES, categorical_features=CATEGORICAL_FEATURES) -> ColumnTransformer:
    """Imputation, standardisation (numériques) et encodage (catégorielles), non ajustés."""
    numeric = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler())
    categorical = make_pipeline(
        SimpleImputer(strategy="most_frequent", keep_empty_features=True),
        OneHotEncoder(drop="first", handle_unknown="ignore", sparse_output=False),
    )
    transformer = ColumnTransformer(
        [("num", numeric, list(numeric_features)), ("cat", categorical, list(categorical_features))],
        verbose_feature_names_out=True,
    )
    return transformer.set_output(transform="pandas")


def fit_preprocessor(training: pd.DataFrame) -> ColumnTransformer:
    """Ajuste les transformations sur **l'apprentissage seulement**."""
    return build_preprocessor().fit(_features_for_transform(training))


def transform(preprocessor: ColumnTransformer, frame: pd.DataFrame) -> pd.DataFrame:
    matrix = preprocessor.transform(_features_for_transform(frame))
    matrix.index = frame.index
    return matrix.astype("float64")


def _features_for_transform(frame: pd.DataFrame) -> pd.DataFrame:
    return typed_features(frame, NUMERIC_FEATURES, CATEGORICAL_FEATURES)


def typed_features(frame: pd.DataFrame, numeric_features, categorical_features) -> pd.DataFrame:
    """Colonnes demandées : numériques en float64, catégorielles en objets avec ``NaN`` si absentes."""
    features = frame[[*numeric_features, *categorical_features]].copy()
    for name in numeric_features:
        features[name] = pd.to_numeric(features[name], errors="coerce").astype("float64")
    for name in categorical_features:
        features[name] = features[name].astype(object).where(features[name].notna(), np.nan)
    return features
