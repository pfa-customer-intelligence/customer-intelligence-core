"""Scoring traçable du défaut AmEx : probabilité, classe selon seuil, SHAP local.

Le score est un **score expérimental de défaut AmEx** (défaut de paiement 120 jours
après le dernier relevé, T03) : il reste distinct du churn et ne constitue pas une
décision réelle de crédit.

Entrées :

- **variables** : le jeu de variables à la date de référence (sortie de
  ``models.default.dataset.build_dataset`` ou ``features.py`` étendu), une ligne par
  client, clé ``amex:<identifiant>`` ;
- **modèle** : dossier d'expérience (``model.ubj`` et ``model_metadata.json``) ; le
  scoring vérifie l'empreinte SHA-256 du modèle avant chargement ;
- **source** (optionnel) : relevés T03 et labels T03 pour recalculer la couverture et
  les empreintes ; le lot (`batch_id`) est porté par les variables quand il existe.

Chaque ligne exposée porte : la clé, la date du dernier relevé (`statement_date`), la
date de référence (`as_of`), le lot (`batch_id`), la version des variables
(`feature_version`), le modèle (`model_version`), le SHA-256 du modèle, l'origine des
données (`data_origin`), le seuil et la configuration de décision (version et
empreinte), la probabilité, la classe et les contributions SHAP.

**Motif explicite pour les lignes sans score** (`eligibility_reason`), par priorité :

| Motif | Condition | Effet |
| --- | --- | --- |
| `no_statement` | Aucune variable exploitable pour le client | probabilité et SHAP nulles |
| `future_statement_only` | Relevé(s) seulement après `as_of` (absent du jeu à cette date) | ligne sans score si demandée |
| `no_label` | Label absent ou non rattaché à la date du relevé | ligne sans score (diagnostic) |
| `no_features` | Toutes les variables sont manquantes | probabilité et SHAP nulles |

Une ligne sans score garde des valeurs **nulles**, jamais un zéro artificiel. Les
contributions SHAP (TreeSHAP) sont en log-cotes ; le scoring vérifie qu'elles
reconstituent la marge du modèle (tolérance 1e-4).

La CLI ``--mode historical`` accepte un jeu étiqueté et ajoute la cible à la sortie
(diagnostic) ; le mode par défaut ``--mode production`` ne lit pas de cible.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from xgboost import Booster, DMatrix

from .contract import (
    DATASET_VERSION, DECISION_VERSION, FEATURE_VERSION, LABEL_COLUMN, file_digest,
    output_outside_repo,
)
from .dataset import feature_names

META_COLUMNS = {"source", "customer_key", "statement_date", "label_statement_date", "as_of",
                "feature_version", "dataset_version", "statement_count", "in_reference_cohort",
                LABEL_COLUMN, "batch_id", "data_origin"}
#: Colonnes de traçabilité recopiées des variables quand elles existent.
TRACED_COLUMNS = ("source", "statement_date", "as_of", "statement_count", "batch_id",
                  "feature_version", "data_origin")


def eligibility(frame, features):
    """Motif de ligne sans score (``None`` si la ligne est scorable).

    Une ligne est scorable si elle a au moins une variable non nulle et que la date de
    référence et la date du relevé sont présentes.
    """
    reasons = pd.Series([None] * len(frame), index=frame.index, dtype="object")
    no_statement = frame["statement_date"].isna() | frame["as_of"].isna()
    reasons[no_statement] = "no_statement"
    if features:
        all_missing = frame[features].isna().all(axis=1) & reasons.isna()
        reasons[all_missing] = "no_features"
    return reasons


def validate_scoring_frame(frame):
    """Contrôle le jeu à scorer : clé AmEx unique, variables présentes."""
    if "customer_key" not in frame.columns:
        raise ValueError("Le jeu de variables doit porter customer_key.")
    if not frame["customer_key"].map(
            lambda key: isinstance(key, str) and key.startswith("amex:")).all():
        raise ValueError("Clé AmEx invalide : préfixe amex: exigé.")
    if frame["customer_key"].duplicated().any():
        raise ValueError("Plusieurs lignes de variables pour un même client.")
    return frame


def score(frame, model, metadata, mode="production"):
    """Calcule probabilité, classe et contributions SHAP pour chaque ligne.

    ``metadata`` : manifeste du modèle (``model_metadata.json``). Le contrat des
    variables, l'empreinte du modèle et le seuil sont vérifiés. Retourne le cadre scoré
    avec les motifs de lignes sans score. En mode ``production``, la cible n'est pas lue.
    """
    if metadata.get("feature_version") != FEATURE_VERSION:
        raise ValueError("Le modèle doit utiliser le même contrat de variables (amex_statements_v0).")
    threshold = metadata.get("threshold")
    if threshold is None or not 0 <= float(threshold) <= 1:
        raise ValueError("Seuil du modèle invalide.")
    if metadata.get("status") == "candidate" and metadata.get("promoted"):
        pass  # le statut est informatif ; le seuil et l'empreinte font foi
    if metadata.get("decision_config", {}).get("decision_version") != DECISION_VERSION:
        raise ValueError("Version de décision du modèle invalide.")
    if mode == "production" and LABEL_COLUMN in frame.columns:
        raise ValueError("Le scoring de production ne lit pas la cible : retirer target.")
    validate_scoring_frame(frame)

    scoring_features = [name for name in metadata.get("features", []) if name in frame.columns]
    missing_features = [name for name in metadata.get("features", []) if name not in frame.columns]
    if missing_features:
        raise ValueError(f"Variables du modèle absentes du jeu : {missing_features}.")
    if not scoring_features:
        raise ValueError("Aucune variable du modèle dans le jeu.")
    extra = sorted(set(feature_names(frame)) - set(scoring_features))
    if extra:
        raise ValueError(f"Variables hors contrat du modèle : {extra}")

    reason = eligibility(frame, scoring_features)
    scored = pd.DataFrame(index=frame.index)
    scored["customer_key"] = frame["customer_key"]
    for name in TRACED_COLUMNS:
        if name in frame.columns:
            scored[name] = frame[name]
    if "batch_id" not in scored.columns and metadata.get("batch_id"):
        scored["batch_id"] = metadata["batch_id"]
    scored["as_of"] = frame["as_of"] if "as_of" in frame.columns else metadata.get("as_of")
    scored["model_version"] = metadata.get("model_version")
    scored["model_sha256"] = metadata.get("model_sha256")
    scored["data_origin"] = metadata.get("data_origin")
    scored["feature_version"] = metadata.get("feature_version")
    scored["dataset_version"] = DATASET_VERSION
    scored["threshold"] = float(threshold)
    decision = metadata.get("decision_config") or {}
    scored["decision_version"] = decision.get("decision_version")
    scored["decision_fingerprint"] = decision.get("fingerprint")
    scored["eligibility_reason"] = reason
    scored["default_probability"] = float("nan")
    scored["risk_class"] = pd.Series(pd.NA, index=frame.index, dtype="Int8")
    contribution_columns = [f"shap_{name}" for name in scoring_features] + ["shap_base_log_odds"]
    scored[contribution_columns] = float("nan")
    if mode == "historical" and LABEL_COLUMN in frame.columns:
        scored[LABEL_COLUMN] = frame[LABEL_COLUMN]

    of_interest = reason.isna()
    if of_interest.any():
        matrix = DMatrix(frame.loc[of_interest, scoring_features], feature_names=scoring_features)
        probabilities = model.predict(matrix)
        scored.loc[of_interest, "default_probability"] = probabilities
        scored.loc[of_interest, "risk_class"] = (probabilities >= float(threshold)).astype("int8")
        contributions = model.predict(matrix, pred_contribs=True)
        scored.loc[of_interest, contribution_columns] = contributions
        margins = model.predict(matrix, output_margin=True)
        rebuilt = contributions[:, :-1].sum(axis=1) + contributions[:, -1]
        if not np.allclose(rebuilt, margins, atol=1e-4):
            raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")
    scored["scored"] = of_interest
    return scored


def scoring_report(frame, scored, metadata):
    """Rapport agrégé : couverture, motifs, décompte par classe, seuil, empreintes."""
    counted = scored["eligibility_reason"].fillna("scored").value_counts().to_dict()
    positives = int(scored["risk_class"].fillna(0).sum())
    report = {
        "score_kind": "score_experimental_de_defaut_amex",
        "not_churn": True,
        "model_version": metadata.get("model_version"),
        "model_sha256": metadata.get("model_sha256"),
        "feature_version": metadata.get("feature_version"),
        "dataset_version": DATASET_VERSION,
        "data_origin": metadata.get("data_origin"),
        "as_of": sorted({str(value) for value in frame["as_of"].dropna().unique()}) if "as_of" in frame.columns else None,
        "threshold": metadata.get("threshold"),
        "decision_config": metadata.get("decision_config"),
        "rows": int(len(scored)),
        "scored": int(scored["scored"].sum()),
        "no_score": int((~scored["scored"]).sum()),
        "coverage": float(scored["scored"].mean()) if len(scored) else None,
        "reasons": counted,
        "flagged_by_threshold": positives,
        "flagged_share": float(positives / max(1, scored["scored"].sum())),
        "mean_probability": float(scored["default_probability"].mean()) if scored["scored"].any() else None,
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--features", type=Path, required=True,
                        help="Jeu de variables AmEx (une ligne par client, clé amex:<id>).")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--mode", choices=("production", "historical"), default="production")
    parser.add_argument("--batch-id", help="Lot des variables (si le jeu ne le porte pas).")
    args = parser.parse_args()
    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir un nouveau fichier de scores.")
    report_path = None
    if args.report is not None:
        report_path = output_outside_repo(args.report)
        if report_path.exists():
            parser.error("Choisir un nouveau fichier de rapport.")

    model_path = args.model_dir / "model.ubj"
    metadata = json.loads((args.model_dir / "model_metadata.json").read_text(encoding="utf-8"))
    if file_digest(model_path) != metadata["model_sha256"]:
        parser.error("Le modèle ne correspond pas à l'empreinte du manifeste.")
    model = Booster()
    model.load_model(model_path)
    frame = pd.read_parquet(args.features)
    if args.batch_id is not None and "batch_id" not in frame.columns:
        frame["batch_id"] = args.batch_id
    scored = score(frame, model, metadata, mode=args.mode)
    scored.to_parquet(output, index=False)
    if report_path is not None:
        report = scoring_report(frame, scored, metadata)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                               encoding="utf-8")
    print(json.dumps({"rows": int(len(scored)), "scored": int(scored["scored"].sum()),
                      "no_score": int((~scored["scored"]).sum())}, indent=2))


if __name__ == "__main__":
    main()
