"""Jeu de défaut AmEx : jointure strictement AmEx, cohorte de référence et partitions.

Entrées :

- **relevés** : ``statements.parquet`` de T03 (``source = 'amex'``, ``customer_ID``,
  ``S_2`` DATE, variables ``B_*``, ``D_*``, ``P_*``, ``R_*``, ``S_*``).
- **labels** : ``labels.parquet`` de T03 (``source = 'amex'``, ``customer_ID``,
  ``target`` 0/1). La cible est un **défaut de paiement** 120 jours après le **dernier**
  relevé du client ; ce n'est pas un churn.

La jointure est strictement AmEx : ``source = 'amex'`` des deux côtés et
``customer_ID`` de part et d'autre, clé ``amex:<identifiant>``. Un identifiant d'une
autre source ne peut pas entrer dans le jeu : la clé porte le préfixe et la source est
revérifiée sur les deux tables.

**Rattachement du label.** Le label d'un client est rattaché au **véritable dernier
relevé** de sa cohorte : la date du dernier relevé du client dans le fichier complet
(``statements.parquet``), avant tout filtre ``as_of``. Le jeu d'entraînement prend le
dernier relevé du client à la date de référence ``as_of`` ; les deux lignes ne sont
jointes que si ces dates coïncident exactement (``statement_date == label_statement_date``).
Sinon la ligne est laissée sans label : aucun label n'est glissé sur un relevé
intermédiaire. La cohorte de référence de T03 est le 2018-03-31 : tous les derniers
relevés de la remise sont en mars 2018, donc pour ``as_of = 2018-03-31`` les deux dates
coïncident pour tous les clients ; pour une date antérieure, seuls les clients dont le
dernier relevé tombe à cette date sont étiquetables (voir ``build_dataset``).

**Partitions.** Tous les derniers relevés documentés sont en mars 2018 : une
séparation temporelle honnête n'est pas possible. Les partitions sont donc aléatoires,
**stratifiées sur la cible et par client** (un client = une ligne = une partition),
graine 42 : 60 % apprentissage, 20 % validation, 20 % test final réservé. Le test final
n'est utilisé qu'une fois, pour le rapport ; la validation choisit le seuil et les
hyperparamètres éventuels. La répartition exacte est calculée sur les effectifs de
chaque classe.
"""

import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .contract import (
    DATASET_VERSION, DATE_COLUMN, FAMILIES, FEATURE_VERSION, ID_COLUMN, KEY_PREFIX,
    LABEL_COLUMN, SOURCE, validate_labels,
)
from .features import HISTORIC_COLUMNS, collect_features, feature_columns, statement_columns, text_columns

SEED = 42
SPLITS = ("train", "validation", "test")
SPLIT_FRACTIONS = (0.6, 0.2, 0.2)
#: Colonnes du jeu laissées hors des variables : identifiants, dates, label, version.
META_COLUMNS = {"source", "customer_key", "statement_date", "label_statement_date", "as_of",
                "dataset_version", "feature_version"}


def sha256_frame(frame, columns):
    """Empreinte SHA-256 d'un sous-ensemble de colonnes (lignes dans l'ordre)."""
    return hashlib.sha256(frame[columns].to_csv(index=False).encode("utf-8")).hexdigest()


def parquet_cohort_dates(db):
    """Récupère la date du dernier relevé de chaque client depuis la vue DuckDB."""
    return dict(db.execute("""
        SELECT customer_ID, max(S_2) FROM amex_statements GROUP BY customer_ID
    """).fetchall())


def reference_cohort_dates(statements):
    """Date du véritable dernier relevé de chaque client de la cohorte complète.

    Retourne ``{customer_ID: dernière date S_2}``. C'est la date à laquelle le label T03
    (défaut à 120 jours après le dernier relevé) est rattaché.
    """
    return statements.groupby(ID_COLUMN, observed=True)[DATE_COLUMN].max().to_dict()


def verify_labels(statements, labels):
    """Contrôle le rattachement du label au dernier relevé de sa cohorte.

    Retourne un rapport agrégé (sans identifiant) : clients de la cohorte, labels,
    derniers relevés en mars 2018, part couverte et prévalence, dates extrêmes.
    Un label sans relevé, une source autre qu'AmEx, une cible hors {0, 1} ou une clé
    dupliquée échouent.
    """
    return validate_label_cohort(reference_cohort_dates(statements), labels)


def validate_label_cohort(last, labels):
    validate_labels(labels)
    ids = labels[ID_COLUMN]
    missing_ids = sorted(set(ids) - set(last))
    if missing_ids:
        raise ValueError(f"{len(missing_ids)} labels sans relevé dans statements.")
    dates = pd.Series([last[str(customer)] for customer in ids], index=ids.index, dtype="object")
    march = dates.map(lambda value: (value.year, value.month) == (2018, 3))
    return {
        "customers_in_statements": len(last),
        "labels": int(len(labels)),
        "labels_with_statement": int(dates.notna().sum()),
        "last_statement_in_march_2018": int(march.sum()),
        "share_last_statement_in_march_2018": float(march.mean()) if len(march) else None,
        "prevalence": float(labels[LABEL_COLUMN].mean()),
        "min_label_statement_date": dates.min().isoformat() if dates.notna().any() else None,
        "max_label_statement_date": dates.max().isoformat() if dates.notna().any() else None,
    }


def build_dataset(statements_path, labels_path, as_of):
    """Jeu complet à ``as_of`` : une ligne par client, label rattaché, motifs.

    Retourne ``(frame, report)``. ``frame`` porte : ``customer_key``, ``statement_date``
    (dernier relevé au plus tard à ``as_of``), ``label_statement_date`` (dernier relevé de
    la cohorte), ``as_of``, ``statement_count``, ``target`` (nul si le label n'est pas
    rattaché à la date du relevé), ``dataset_version`` et les variables ``<variable>_last``.

    Le label n'est posé que si ``statement_date == label_statement_date`` : c'est le
    véritable dernier relevé de la cohorte. Un client dont le dernier relevé de la
    cohorte est postérieur à ``as_of`` n'a pas de label à cette date (il n'est pas dans
    la cohorte étiquetée) ; il est compté dans ``labels_not_at_as_of``.
    """
    reference_date = pd.Timestamp(as_of).date()
    with duckdb.connect(config={"memory_limit": "2GB", "threads": 2}) as db:
        features = collect_features(db, statements_path, reference_date).to_pandas()
        columns = statement_columns(db, statements_path)
        cohort_dates = parquet_cohort_dates(db)
    labels = pd.read_parquet(labels_path)
    checked = validate_label_cohort(cohort_dates, labels)
    names = feature_columns(columns)
    model_columns = [f"{name.lower()}_last" for name in names]
    features = features.astype(dict.fromkeys(model_columns, "float64"), copy=False)
    excluded_text = text_columns(columns)

    label_table = pd.DataFrame({
        "customer_key": [KEY_PREFIX + str(value) for value in labels[ID_COLUMN]],
        "label_statement_date": np.asarray(
            [cohort_dates[str(value)] for value in labels[ID_COLUMN]], dtype="object"),
        LABEL_COLUMN: labels[LABEL_COLUMN].to_numpy(dtype="float64"),
    })
    frame = features.merge(label_table, on="customer_key", how="left", validate="one_to_one")
    same_date = frame["label_statement_date"].notna() & (
        pd.to_datetime(frame["statement_date"]).eq(pd.to_datetime(frame["label_statement_date"])))
    frame.loc[~same_date, LABEL_COLUMN] = np.nan
    frame["in_reference_cohort"] = same_date
    frame["dataset_version"] = DATASET_VERSION
    frame = frame.sort_values("customer_key", kind="stable").reset_index(drop=True)

    total = len(cohort_dates)
    known = len(features)
    # Un label hors cohorte à ``as_of`` : le dernier relevé de la cohorte du client est
    # postérieur à la date de référence (aucune ligne pour lui à cette date).
    labels_future = sum(cohort_dates[key] > reference_date for key in labels[ID_COLUMN])
    report = {
        "as_of": reference_date.isoformat(),
        "dataset_version": DATASET_VERSION,
        "feature_version": FEATURE_VERSION,
        "customers_in_statements": total,
        "customers_known_at_as_of": known,
        "customers_future_statement_only": total - known,
        "labels": int(len(labels)),
        "labels_with_statement": checked["labels_with_statement"],
        "labels_not_at_as_of": int((frame["label_statement_date"].notna() & ~same_date).sum()),
        "labels_outside_cohort_at_as_of": labels_future,
        "labels_attached": int(frame[LABEL_COLUMN].notna().sum()),
        "no_label": int(frame[LABEL_COLUMN].isna().sum()),
        "prevalence": float(frame[LABEL_COLUMN].mean()) if frame[LABEL_COLUMN].notna().any() else None,
        "families": {family: sum(1 for name in names if name.startswith(family + "_"))
                     for family in FAMILIES},
        "feature_columns": model_columns,
        "historic_columns": [f"{name.lower()}_last" for name in HISTORIC_COLUMNS],
        "excluded_text_columns": excluded_text,
    }
    return frame, report


def split_by_customer(frame, seed=SEED, fractions=SPLIT_FRACTIONS):
    """Répartition aléatoire stratifiée sur la cible, par client (une ligne par client).

    La graine est fixe. Chaque classe est répartie en blocs ``train / validation / test``
    selon les fractions ; l'ordre de tirage est un mélange déterministe
    (``numpy.random.default_rng(seed)``) des clés triées. Le même jeu et la même graine
    donnent les mêmes partitions. Retourne ``({nom: frame}, rapport)`` ; le rapport donne
    effectifs, positifs et prévalence par partition, et le nombre de lignes sans label
    écartées. Le test final est réservé : il n'est utilisé qu'au rapport d'évaluation.
    """
    if frame["customer_key"].duplicated().any():
        raise ValueError("Une ligne par client est exigée avant le découpage.")
    labeled = frame.loc[frame[LABEL_COLUMN].notna()].copy()
    if labeled.empty:
        raise ValueError("Aucun label rattaché : découpage impossible.")
    rng = np.random.default_rng(seed)
    chosen = {name: set() for name in SPLITS}
    for value in (0.0, 1.0):
        keys = labeled.loc[labeled[LABEL_COLUMN].eq(value), "customer_key"].sort_values().to_numpy()
        order = rng.permutation(len(keys))
        total = len(keys)
        n_train = int(round(total * fractions[0]))
        n_validation = min(int(round(total * fractions[1])), total - n_train)
        for position, index in enumerate(order):
            if position < n_train:
                name = "train"
            elif position < n_train + n_validation:
                name = "validation"
            else:
                name = "test"
            chosen[name].add(keys[index])
    result = {}
    for name in SPLITS:
        result[name] = labeled.loc[labeled["customer_key"].isin(chosen[name])].sort_values(
            "customer_key", kind="stable").reset_index(drop=True)
    report = {
        "seed": seed,
        "strategy": "aleatoire_stratifie_par_client",
        "fractions": dict(zip(SPLITS, fractions)),
        "partitions": {
            name: {"rows": int(len(part)),
                   "positives": int(part[LABEL_COLUMN].sum()),
                   "prevalence": float(part[LABEL_COLUMN].mean()) if len(part) else None}
            for name, part in result.items()
        },
        "excluded_without_label": int(frame[LABEL_COLUMN].isna().sum()),
    }
    return result, report


def feature_names(frame):
    """Variables du jeu : colonnes ``<variable>_last`` (hors métadonnées et cible)."""
    return [name for name in frame.columns if name.endswith("_last")]


def save_report(path, report):
    Path(path).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
