"""Vérifier la remise AmEx T03 (ou la fixture) : accès, empreintes, schéma, clés, labels.

Contrôle la remise locale ``statements.parquet``, ``labels.parquet`` et ``manifest.json``
de T03 (ou leur équivalent MinIO relu localement). Le manifeste T03 est la référence des
empreintes, lignes et de la prévalence. Le rapport produit ne contient que des agrégats,
jamais d'identifiant client.

Contrôle aussi le contrat des vues Gold ``gold_amex_statements`` et
``gold_amex_labels`` (T06/T08) : colonnes de la table ``staging`` (noms du fichier en
minuscules, colonnes techniques ``_batch_pk``, ``_source``, ``_origin``,
``_row_number``, ``customer_key``) et ``batch_id``.

Si la remise réelle est absente, la commande le signale explicitement
(``status = missing``) et liste les fichiers manquants : la recette réelle reste
ouverte, la fixture ne la remplace pas.
"""

import argparse
import json
from pathlib import Path

import duckdb
import pandas as pd

from .contract import (
    DATE_COLUMN, ID_COLUMN, LABEL_COLUMN, SOURCE, check_manifest, file_digest,
    output_outside_repo,
)
from .dataset import _read_statements, verify_labels

#: Colonnes minimales du contrat Silver T03 (dictionary.md).
STATEMENTS_REQUIRED = {"source", "is_synthetic", ID_COLUMN, DATE_COLUMN}
LABELS_REQUIRED = {"source", ID_COLUMN, LABEL_COLUMN}
#: Colonnes techniques des vues Gold (contrat ingestion-staging, T06/T08).
GOLD_TECHNICAL = {"_batch_pk", "_source", "_origin", "_row_number", "customer_key", "batch_id"}


def gold_contract_columns(table, columns):
    """Contrôle la présence des colonnes du contrat Gold ``gold_amex_statements`` / ``_labels``.

    ``columns`` : schéma réel de la vue Gold (noms en minuscules). Retourne la liste des
    colonnes manquantes (vide si le contrat est respecté).
    """
    columns = {name.lower() for name in columns}
    if table == "gold_amex_statements":
        required = GOLD_TECHNICAL | {"source", "is_synthetic", "customer_id", "s_2"}
        has_variable = any(name[:2] in {f"{family}_" for family in "bdprs"} for name in columns)
        missing = required - columns
        return sorted(missing) if has_variable else sorted(missing | {"<variable>"})
    if table == "gold_amex_labels":
        required = GOLD_TECHNICAL | {"source", "customer_id", "target"}
        return sorted(required - columns)
    raise ValueError(f"Table Gold inconnue : {table}.")


def check_gold_views(db, statements_view="gold_amex_statements", labels_view="gold_amex_labels"):
    """Contrôle les vues Gold dans une connexion DuckDB (si elles existent)."""
    report = {}
    for table, view in (("gold_amex_statements", statements_view), ("gold_amex_labels", labels_view)):
        columns = [row[0] for row in db.execute(f"DESCRIBE {table}").fetchall()]
        missing = gold_contract_columns(table, columns)
        report[table] = {"columns": len(columns), "missing": missing, "valid": not missing}
    return report


def verify_source(statements, labels, manifest=None, expected_origin="observed"):
    """Contrôle complet de la remise : accès, empreintes, schéma, clés, labels.

    ``expected_origin`` : ``observed`` pour la remise réelle (``is_synthetic = false``),
    ``synthetic`` pour la fixture (``is_synthetic = true``). Retourne un rapport agrégé.
    """
    statements, labels = Path(statements), Path(labels)
    checks, missing = [], []
    for name, path in (("statements", statements), ("labels", labels), ("manifest", Path(manifest) if manifest else None)):
        if path is None:
            continue
        if not path.exists():
            missing.append(str(path))
    if missing:
        return {"status": "missing", "source": SOURCE, "missing": missing,
                "expected_origin": expected_origin, "checks": checks,
                "note": "Remise T03 introuvable : la recette réelle reste ouverte."}

    manifest_summary = None
    if manifest is not None:
        manifest_summary = check_manifest(Path(manifest), statements, labels)
        checks.append({"check": "manifest_sha256", "ok": True,
                       "detail": manifest_summary.source_sha256})
    else:
        checks.append({"check": "manifest_sha256", "ok": True, "detail": "manifeste non fourni"})

    frames = {"statements": _read_statements(statements), "labels": None}
    raw_labels = pd.read_parquet(labels)
    if not LABELS_REQUIRED <= set(raw_labels.columns):
        raise ValueError(f"labels : colonnes manquantes {sorted(LABELS_REQUIRED - set(raw_labels.columns))}.")
    if not raw_labels["source"].eq(SOURCE).all():
        raise ValueError("labels : source différente de 'amex'.")
    if not raw_labels[ID_COLUMN].astype(str).map(lambda value: bool(value.strip())).all():
        raise ValueError("labels : customer_ID manquant ou vide.")
    raw_labels[ID_COLUMN] = raw_labels[ID_COLUMN].astype(str)
    if raw_labels[ID_COLUMN].duplicated().any():
        raise ValueError("labels : plusieurs lignes pour un même client.")
    if not raw_labels[LABEL_COLUMN].isin([0, 1]).all():
        raise ValueError("labels : target hors {0, 1} ou manquant.")
    frames["labels"] = raw_labels

    statements_frame = frames["statements"]
    expected_flag = expected_origin == "synthetic"
    if "is_synthetic" in statements_frame.columns:
        actual = bool(statements_frame["is_synthetic"].iloc[0]) if len(statements_frame) else None
        uniform = statements_frame["is_synthetic"].nunique(dropna=False) == 1
        origin_ok = uniform and actual is expected_flag
        checks.append({"check": "statements_is_synthetic", "ok": origin_ok,
                       "expected": expected_flag, "actual": actual, "uniform": bool(uniform)})
        if not origin_ok:
            raise ValueError("statements : is_synthetic ne correspond pas à l'origine attendue "
                             f"({expected_origin}).")
    if statements_frame.duplicated([ID_COLUMN, DATE_COLUMN]).any():
        raise ValueError("relevés : clé (customer_ID, S_2) dupliquée.")
    checks.append({"check": "statements_key_unique", "ok": True,
                   "rows": int(len(statements_frame)), "customers": int(statements_frame[ID_COLUMN].nunique())})

    label_report = verify_labels(statements_frame, raw_labels)
    if manifest_summary is not None:
        if manifest_summary.lines.get("labels.parquet") is not None:
            if manifest_summary.lines["labels.parquet"] != int(len(raw_labels)):
                raise ValueError("labels : nombre de lignes différent du manifeste T03.")
            checks.append({"check": "labels_lines", "ok": True,
                           "rows": int(len(raw_labels))})
        if manifest_summary.lines.get("statements.parquet") is not None:
            if manifest_summary.lines["statements.parquet"] != int(len(statements_frame)):
                raise ValueError("statements : nombre de lignes différent du manifeste T03.")
            checks.append({"check": "statements_lines", "ok": True,
                           "rows": int(len(statements_frame))})
        if manifest_summary.prevalence is not None:
            delta = abs(manifest_summary.prevalence - label_report["prevalence"])
            if delta > 1e-6:
                raise ValueError("labels : prévalence différente du manifeste T03.")
            checks.append({"check": "prevalence_matches_manifest", "ok": True,
                           "prevalence": label_report["prevalence"]})

    return {
        "status": "ok",
        "source": SOURCE,
        "expected_origin": expected_origin,
        "data_origin": expected_origin,
        "sha256": {"statements": file_digest(statements), "labels": file_digest(labels),
                   **({"manifest": file_digest(Path(manifest))} if manifest else {})},
        "labels_report": label_report,
        "checks": checks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--statements", type=Path, default=Path("../data/amex/silver/statements.parquet"))
    parser.add_argument("--labels", type=Path, default=Path("../data/amex/silver/labels.parquet"))
    parser.add_argument("--manifest", type=Path, default=Path("../data/amex/silver/manifest.json"))
    parser.add_argument("--expected-origin", choices=("observed", "synthetic"), default="observed")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = verify_source(args.statements, args.labels, args.manifest, args.expected_origin)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.report is not None:
        target = output_outside_repo(args.report)
        target.write_text(text + "\n", encoding="utf-8")
    print(text)
    raise SystemExit(0 if report["status"] == "ok" else 2)


if __name__ == "__main__":
    main()
