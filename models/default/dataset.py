"""Construction du jeu client T14 depuis l'export Silver AmEx (hors dépôt).

Le jeu comporte une ligne par client :

- ``customer_key`` = ``amex:<customer_ID>`` ;
- ``prediction_at`` = date du dernier relevé ``S_2`` ;
- ``n_statements`` = nombre de relevés du client ;
- ``partition`` = split stratifié par client (60 / 20 / 20, graine 42) ;
- ``target`` = défaut de paiement à 120 jours (cible T03, jamais un churn) ;
- les 188 variables du **dernier relevé**, sans identifiant ni date comme feature.

Le chargement de ``statements.parquet`` se fait par lots, sans charger les 5,5 M de
relevés d'un coup. Aucun fichier produit ici ne doit être écrit dans le dépôt.
"""

import argparse
import hashlib
import json
import platform
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from sklearn.model_selection import train_test_split

from .contract import (
    CATEGORICAL_FEATURES, DATASET_COLUMNS, EXPECTED_SILVER, FEATURES, KEY_PREFIX, LABEL_COLUMNS,
    LABEL_VERSION, FEATURE_VERSION, MODEL_FEATURES, PARTITIONS, SEED, SOURCE, SPLIT_FRACTIONS,
    STATEMENT_COLUMNS, TARGET_DESCRIPTION, TARGET_HORIZON_DAYS,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_CATEGORICAL_SET = set(CATEGORICAL_FEATURES)


def file_digest(path):
    """SHA-256 d'un fichier, lu par blocs (adapté aux gros Parquet)."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def output_outside_repo(path):
    """Refuse tout artefact contenant des données client dans le dépôt."""
    resolved = Path(path).resolve()
    if resolved.is_relative_to(REPO_ROOT):
        raise ValueError("Les artefacts de données T14 doivent être stockés hors du dépôt.")
    return resolved


def verify_silver_file(path, expected):
    """Vérifie taille et SHA-256 d'un fichier Silver T03 de référence."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier Silver introuvable : {path}")
    size = path.stat().st_size
    if expected.get("bytes") is not None and size != expected["bytes"]:
        raise ValueError(
            f"Taille inattendue pour {path.name} : {size} au lieu de {expected['bytes']}."
        )
    digest = file_digest(path)
    if digest != expected["sha256"]:
        raise ValueError(
            f"SHA-256 inattendu pour {path.name} : {digest} au lieu de {expected['sha256']}."
        )
    return digest


def _validate_statements(frame, *, check_duplicates=True):
    # Copie superficielle : pandas 3 (copy-on-write) ne duplique que les colonnes
    # réaffectées ci-dessous, pas les 192 colonnes du lot.
    frame = frame.copy(deep=False)
    missing = set(STATEMENT_COLUMNS) - set(frame.columns)
    extra = set(frame.columns) - set(STATEMENT_COLUMNS)
    if missing or extra:
        raise ValueError(
            "Colonnes statements non conformes au contrat T14 "
            f"(manquantes={sorted(missing)}, en trop={sorted(extra)})."
        )
    if frame.empty:
        raise ValueError("Le fichier statements est vide.")
    if frame["customer_ID"].isna().any() or frame["customer_ID"].astype("string").str.strip().eq("").any():
        raise ValueError("customer_ID ne peut pas être nul ou vide dans statements.")
    if frame["S_2"].isna().any():
        raise ValueError("S_2 ne peut pas être nul dans statements.")
    if not frame["source"].eq(SOURCE).all():
        raise ValueError("Toutes les lignes statements doivent porter source = 'amex'.")
    if frame["is_synthetic"].isna().any() or frame["is_synthetic"].astype("bool").any():
        raise ValueError("L'export Silver AmEx observé doit porter is_synthetic = False.")
    dates = pd.to_datetime(frame["S_2"], errors="coerce")
    if dates.isna().any():
        raise ValueError("S_2 contient une date invalide.")
    frame["S_2"] = dates.astype("datetime64[ns]")
    frame["customer_ID"] = frame["customer_ID"].astype("string")
    frame["source"] = frame["source"].astype("string")
    for name in FEATURES:
        if name in _CATEGORICAL_SET:
            continue
        if not pd.api.types.is_numeric_dtype(frame[name]) or pd.api.types.is_bool_dtype(frame[name]):
            raise ValueError(f"Variable numérique attendue dans statements : {name}.")
    if check_duplicates and frame.duplicated(["customer_ID", "S_2"]).any():
        raise ValueError("Clé (customer_ID, S_2) dupliquée dans statements.")
    return frame


def validate_labels(labels):
    """Contrôle le fichier labels T03 : une ligne par client, cible binaire."""
    labels = labels.copy()
    if set(labels.columns) != set(LABEL_COLUMNS):
        raise ValueError("Le fichier labels doit contenir exactement source, customer_ID, target.")
    if labels.empty:
        raise ValueError("Le fichier labels est vide.")
    if labels["customer_ID"].isna().any() or labels["customer_ID"].astype("string").str.strip().eq("").any():
        raise ValueError("customer_ID ne peut pas être nul ou vide dans labels.")
    if not labels["source"].eq(SOURCE).all():
        raise ValueError("Toutes les lignes labels doivent porter source = 'amex'.")
    if labels["target"].isna().any() or not labels["target"].isin([0, 1]).all():
        raise ValueError("target doit être binaire (0 ou 1) et sans valeur nulle.")
    if labels["customer_ID"].duplicated().any():
        raise ValueError("customer_ID dupliqué dans labels.")
    labels["customer_ID"] = labels["customer_ID"].astype(str)
    labels["target"] = labels["target"].astype("int8")
    return labels


def _prepare_latest_for_clients(statements, *, verify_duplicates=True):
    """Dernier relevé par client + comptage, depuis un DataFrame en mémoire."""
    frame = _validate_statements(statements, check_duplicates=verify_duplicates)
    counts = frame["customer_ID"].value_counts().astype("int64")
    latest = (
        frame.sort_values(["customer_ID", "S_2"], kind="mergesort")
        .drop_duplicates("customer_ID", keep="last")
        .reset_index(drop=True)
    )
    return latest[["customer_ID", "S_2", *FEATURES]], counts


def _assemble_clients(latest, counts, labels):
    """Joint le dernier relevé et les labels, contrôle la bijection 1 ↔ 1.

    ``latest`` est un DataFrame frais (extraction) : il est enrichi sur place pour
    éviter de dupliquer les 458 913 × 188 variables. Le tri par ``customer_key``
    est fait ensuite par ``assign_partition``.
    """
    labels = validate_labels(labels)
    if latest["customer_ID"].duplicated().any():
        raise ValueError("Plusieurs derniers relevés pour un même client.")

    latest["customer_ID"] = latest["customer_ID"].astype(str)
    latest_ids = set(latest["customer_ID"])
    label_ids = set(labels["customer_ID"])
    missing_labels = latest_ids - label_ids
    orphan_labels = label_ids - latest_ids
    if missing_labels or orphan_labels:
        raise ValueError(
            "Correspondance statements/labels non bijective "
            f"({len(missing_labels)} client(s) sans label, {len(orphan_labels)} label(s) sans relevé)."
        )

    target_by_id = pd.Series(labels["target"].to_numpy(), index=labels["customer_ID"])
    counts_by_id = pd.Series(counts.to_numpy(), index=counts.index.astype(str))
    if counts_by_id.index.duplicated().any():
        raise ValueError("Comptage des relevés non unique par client.")
    latest["target"] = latest["customer_ID"].map(target_by_id)
    latest["n_statements"] = latest["customer_ID"].map(counts_by_id)
    if latest["target"].isna().any() or latest["n_statements"].isna().any():
        raise ValueError("Correspondance statements/labels non bijective.")
    if (latest["n_statements"] < 1).any():
        raise ValueError("Nombre de relevés invalide pour au moins un client.")
    latest["target"] = latest["target"].astype("int8")
    latest["n_statements"] = latest["n_statements"].astype("int64")

    latest["customer_key"] = KEY_PREFIX + latest["customer_ID"]
    latest["prediction_at"] = latest["S_2"].astype("datetime64[ns]")

    for name in FEATURES:
        if name in _CATEGORICAL_SET:
            latest[name] = latest[name].astype("string")
        else:
            latest[name] = latest[name].astype("float32")

    return latest[["customer_key", "prediction_at", "n_statements", "target", *FEATURES]]


def assign_partition(dataset, seed=SEED, fractions=None):
    """Split stratifié par client (donc par ligne) : 60/20/20 par défaut."""
    fractions = dict(SPLIT_FRACTIONS if fractions is None else fractions)
    if set(fractions) != set(PARTITIONS) or not np.isclose(sum(fractions.values()), 1.0):
        raise ValueError("Les fractions de partition doivent couvrir train, validation et test.")
    if len(dataset) < 10:
        raise ValueError("Trop peu de clients pour créer trois partitions stratifiées.")
    frame = dataset.sort_values("customer_key", kind="mergesort").reset_index(drop=True)
    y = frame["target"].astype("int64").to_numpy()
    indices = np.arange(len(frame))
    rest_idx, test_idx = train_test_split(
        indices, test_size=fractions["test"], random_state=seed, stratify=y,
    )
    train_idx, validation_idx = train_test_split(
        rest_idx, test_size=fractions["validation"] / (fractions["train"] + fractions["validation"]),
        random_state=seed, stratify=y[rest_idx],
    )
    partition = np.empty(len(frame), dtype=object)
    partition[train_idx] = "train"
    partition[validation_idx] = "validation"
    partition[test_idx] = "test"
    frame["partition"] = partition
    for name in PARTITIONS:
        part = frame.loc[frame["partition"].eq(name), "target"]
        if len(part) == 0 or part.nunique() != 2:
            raise ValueError(f"La partition {name} doit contenir les deux classes.")
    return frame[list(DATASET_COLUMNS)]


def build_client_dataset(statements, labels, *, seed=SEED):
    """Construit le jeu client T14 depuis des DataFrames en mémoire (tests, petits lots)."""
    latest, counts = _prepare_latest_for_clients(statements)
    base = _assemble_clients(latest, counts, labels)
    return assign_partition(base, seed=seed)


def extract_last_statements(statements_path, *, batch_size=100_000):
    """Extrait le dernier relevé par client en deux passes, à mémoire bornée.

    Passe 1 : seules les colonnes ``customer_ID`` et ``S_2`` sont lues pour obtenir
    le nombre de relevés et la date du dernier relevé de chaque client.
    Passe 2 : toutes les colonnes sont lues par lots, validées, et seules les
    lignes dont ``S_2`` égale le dernier relevé du client sont conservées.
    Le tableau cumulé ne contient donc jamais qu'un relevé par client (~458 913).
    """
    statements_path = Path(statements_path)
    parquet = pq.ParquetFile(statements_path)
    available = set(parquet.schema_arrow.names)
    missing = set(STATEMENT_COLUMNS) - available
    extra = available - set(STATEMENT_COLUMNS)
    if missing or extra:
        raise ValueError(
            "Colonnes statements.parquet non conformes au contrat T14 "
            f"(manquantes={sorted(missing)}, en trop={sorted(extra)})."
        )
    total_rows = int(parquet.metadata.num_rows)
    if total_rows == 0:
        raise ValueError("Le fichier statements est vide.")

    # Passe 1 : comptage et dernier S_2 par client (colonnes légères uniquement).
    counts = None
    latest_s2 = None
    pass1_batch_size = max(int(batch_size), 500_000)
    for arrow_batch in parquet.iter_batches(
        batch_size=pass1_batch_size, columns=["customer_ID", "S_2"]
    ):
        part = arrow_batch.to_pandas()
        if part["customer_ID"].isna().any() or part["customer_ID"].astype("string").str.strip().eq("").any():
            raise ValueError("customer_ID ne peut pas être nul ou vide dans statements.")
        dates = pd.to_datetime(part["S_2"], errors="coerce")
        if dates.isna().any():
            raise ValueError("S_2 contient une date invalide ou nulle dans statements.")
        dates = dates.astype("datetime64[ns]")
        ids = part["customer_ID"].astype(str)
        batch_counts = ids.value_counts().astype("int64")
        counts = (
            batch_counts
            if counts is None
            else counts.add(batch_counts, fill_value=0).astype("int64")
        )
        batch_latest = dates.groupby(ids.to_numpy()).max()
        latest_s2 = (
            batch_latest
            if latest_s2 is None
            else pd.concat([latest_s2, batch_latest]).groupby(level=0).max()
        )
    if counts is None or latest_s2 is None:
        raise ValueError("Aucun lot lu dans statements.parquet.")
    counts = counts.astype("int64")

    # Passe 2 : toutes les colonnes ; on ne garde que le dernier relevé par client.
    latest_parts = []
    read_rows = 0
    batches = 0
    for arrow_batch in parquet.iter_batches(
        batch_size=batch_size, columns=list(STATEMENT_COLUMNS)
    ):
        batch = arrow_batch.to_pandas()
        batch = _validate_statements(batch)
        read_rows += len(batch)
        batches += 1
        wanted = batch["customer_ID"].map(latest_s2)
        mask = batch["S_2"].eq(wanted).to_numpy()
        selected = batch.loc[mask, ["customer_ID", "S_2", *FEATURES]].copy()
        if len(selected):
            # Types finaux dès le lot : la mémoire cumulée reste en float32/string.
            for name in FEATURES:
                if name in _CATEGORICAL_SET:
                    selected[name] = selected[name].astype("string")
                else:
                    selected[name] = selected[name].astype("float32")
            latest_parts.append(selected)

    if read_rows != total_rows:
        raise ValueError(
            f"Nombre de lignes lues incohérent : {read_rows} au lieu de {total_rows}."
        )
    if not latest_parts:
        raise ValueError("Aucun dernier relevé extrait de statements.parquet.")
    latest_all = pd.concat(latest_parts, ignore_index=True)
    del latest_parts
    if latest_all["customer_ID"].duplicated().any():
        raise ValueError("Plusieurs derniers relevés pour un même client.")
    latest_all = latest_all.sort_values("customer_ID", kind="mergesort").reset_index(drop=True)
    if len(latest_all) != len(counts):
        raise ValueError("Incohérence entre les clients du dernier relevé et le comptage.")
    return latest_all, counts, {"rows_read": read_rows, "batches": batches}


def load_silver(statements_path, labels_path, *, verify=True, batch_size=100_000):
    """Vérifie les entrées Silver puis retourne (dernier relevé, comptage, labels, méta)."""
    statements_path = Path(statements_path)
    labels_path = Path(labels_path)
    hashes = {}
    if verify:
        hashes["statements.parquet"] = verify_silver_file(
            statements_path, EXPECTED_SILVER["statements.parquet"]
        )
        hashes["labels.parquet"] = verify_silver_file(labels_path, EXPECTED_SILVER["labels.parquet"])
    else:
        hashes["statements.parquet"] = file_digest(statements_path)
        hashes["labels.parquet"] = file_digest(labels_path)

    latest, counts, read_meta = extract_last_statements(statements_path, batch_size=batch_size)
    if verify and read_meta["rows_read"] != EXPECTED_SILVER["statements.parquet"]["rows"]:
        raise ValueError(
            f"Nombre de relevés inattendu : {read_meta['rows_read']} "
            f"au lieu de {EXPECTED_SILVER['statements.parquet']['rows']}."
        )
    labels = pq.read_table(labels_path).to_pandas()
    labels = validate_labels(labels)
    if len(labels) != EXPECTED_SILVER["labels.parquet"]["rows"] and verify:
        raise ValueError(f"Nombre de labels inattendu : {len(labels)}.")
    meta = {
        "input_sha256": hashes,
        "input_sizes": {
            "statements.parquet": statements_path.stat().st_size,
            "labels.parquet": labels_path.stat().st_size,
        },
        **read_meta,
    }
    return latest, counts, labels, meta


def validate_dataset(dataset):
    """Contrôle le contrat du jeu client T14 complet (une ligne par client)."""
    if set(dataset.columns) != set(DATASET_COLUMNS):
        missing = sorted(set(DATASET_COLUMNS) - set(dataset.columns))
        extra = sorted(set(dataset.columns) - set(DATASET_COLUMNS))
        raise ValueError(f"Colonnes du jeu T14 non conformes (manquantes={missing}, en trop={extra}).")
    if dataset.empty:
        raise ValueError("Le jeu client T14 est vide.")
    if dataset["customer_key"].isna().any() or dataset["customer_key"].duplicated().any():
        raise ValueError("customer_key doit être unique et non nul.")
    if not dataset["customer_key"].astype(str).str.match(r"^amex:\S.*$").all():
        raise ValueError("customer_key doit suivre amex:<customer_ID>.")
    if dataset["prediction_at"].isna().any():
        raise ValueError("prediction_at ne peut pas être nulle.")
    if not pd.api.types.is_integer_dtype(dataset["n_statements"]) or (dataset["n_statements"] < 1).any():
        raise ValueError("n_statements doit être un entier positif.")
    if dataset["target"].isna().any() or not dataset["target"].isin([0, 1]).all():
        raise ValueError("target doit être binaire et sans valeur nulle.")
    if not dataset["partition"].isin(PARTITIONS).all():
        raise ValueError(f"partition doit valoir l'une de {PARTITIONS}.")
    for name in PARTITIONS:
        part = dataset.loc[dataset["partition"].eq(name), "target"]
        if len(part) == 0 or part.nunique() != 2:
            raise ValueError(f"La partition {name} doit contenir les deux classes.")
    for name in FEATURES:
        if name in _CATEGORICAL_SET:
            if pd.api.types.is_numeric_dtype(dataset[name]) or pd.api.types.is_bool_dtype(dataset[name]):
                raise ValueError(f"Variable catégorielle attendue : {name}.")
        else:
            if not pd.api.types.is_numeric_dtype(dataset[name]) or pd.api.types.is_bool_dtype(dataset[name]):
                raise ValueError(f"Variable numérique attendue : {name}.")
    return dataset


def split_dataset(dataset):
    """Retourne les trois partitions, chacune triée par customer_key."""
    dataset = validate_dataset(dataset)
    parts = {}
    for name in PARTITIONS:
        part = dataset.loc[dataset["partition"].eq(name)].sort_values(
            "customer_key", kind="mergesort"
        ).reset_index(drop=True)
        parts[name] = part
    return parts


def partition_summary(dataset):
    """Agrégats par partition, sans identifiant client."""
    summary = {}
    for name in PARTITIONS:
        part = dataset.loc[dataset["partition"].eq(name)]
        summary[name] = {
            "rows": int(len(part)),
            "defaults": int(part["target"].sum()),
            "prevalence": float(part["target"].astype("float64").mean()) if len(part) else None,
            "n_statements_min": int(part["n_statements"].min()) if len(part) else None,
            "n_statements_max": int(part["n_statements"].max()) if len(part) else None,
            "prediction_at_min": part["prediction_at"].min().date().isoformat() if len(part) else None,
            "prediction_at_max": part["prediction_at"].max().date().isoformat() if len(part) else None,
        }
    return summary


def write_dataset_manifest(dataset, meta, output_path, *, code_revision=None):
    """Écrit le manifeste agrégé du jeu client T14, hors dépôt."""
    manifest = {
        "source": SOURCE,
        "description": "Jeu client T14 AmEx : dernier relevé, comptage et cible défaut à 120 jours.",
        "target": TARGET_DESCRIPTION,
        "horizon_days": TARGET_HORIZON_DAYS,
        "feature_version": FEATURE_VERSION,
        "label_version": LABEL_VERSION,
        "seed": SEED,
        "split_fractions": SPLIT_FRACTIONS,
        "rows": int(len(dataset)),
        "defaults": int(dataset["target"].sum()),
        "prevalence": float(dataset["target"].astype("float64").mean()),
        "statement_feature_count": len(FEATURES),
        "model_feature_count": len(MODEL_FEATURES),
        "numeric_feature_count": len(MODEL_FEATURES) - len(CATEGORICAL_FEATURES),
        "categorical_feature_count": len(CATEGORICAL_FEATURES),
        "partitions": partition_summary(dataset),
        "input": meta,
        "output_sha256": file_digest(output_path) if Path(output_path).exists() else None,
        "python": platform.python_version(),
        "code_revision": code_revision,
        "note": "Contrat T14 proposé, à valider dans docs/contracts/.",
    }
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--statements", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=100_000)
    parser.add_argument("--code-revision", help="SHA Git complet (40 hex) du code exécuté.")
    args = parser.parse_args()

    if args.code_revision and not re.fullmatch(r"[a-f0-9]{40}", args.code_revision):
        parser.error("--code-revision doit être un SHA Git complet de 40 caractères hexadécimaux.")
    output = output_outside_repo(args.output_dir)
    if output.exists():
        parser.error("Choisir un nouveau dossier de sortie (il existe déjà).")

    latest, counts, labels, meta = load_silver(
        args.statements, args.labels, verify=True, batch_size=args.batch_size
    )
    base = _assemble_clients(latest, counts, labels)
    dataset = assign_partition(base, seed=SEED)
    dataset = validate_dataset(dataset)

    output.mkdir(parents=True)
    dataset_path = output / "clients.parquet"
    dataset.to_parquet(dataset_path, index=False, compression="zstd")
    manifest = write_dataset_manifest(
        dataset, meta, dataset_path, code_revision=args.code_revision
    )
    (output / "dataset_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        "output": str(dataset_path),
        "dataset_sha256": manifest["output_sha256"],
        "rows": manifest["rows"],
        "prevalence": round(manifest["prevalence"], 6),
        "partitions": {name: data["rows"] for name, data in manifest["partitions"].items()},
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
