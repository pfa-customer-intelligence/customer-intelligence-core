"""Segmentation risque / valeur : compatible T11 (churn) et T13 (CLV), par source.

Une segmentation par risque ou valeur ne peut croiser que des entrées **de même source**,
compatibles en date et en provenance. Règles :

- source ``kkbox`` : churn T11 (``models/churn``, ``customer_key`` ``kkbox:<msno>``,
  ``prediction_at``, ``probability``) et CLV T13 (``models/clv/kkbox.py``,
  ``monthly_revenue``, ``revenue_clv`` nulle avec motif ``no_survival_model`` faute de
  modèle de survie KKBox, ``amount_unit = source``, ``data_origin = observed``) ;
- source ``telco`` : churn et survie/CLV T12/T13 sont synthétiques (``data_origin =
  synthetic``) et ne se mélangent jamais avec du observé ;
- source ``bank`` (TTRS) : **aucun score de churn ni CLV** (TTRS ne fournit ni revenu, ni
  marge, ni devise ; voir contrat CLV v1). Le module comportemental TTRS s'exécute
  indépendamment de cette règle : aucun segment risque ou valeur n'est produit pour
  TTRS, seulement un motif documenté ;
- source ``amex`` : le défaut AmEx est un **score de défaut**, distinct du churn : il
  n'entre pas dans la règle risque / valeur.

Le croisement est refusé (``ValueError``) si les clés ne portent pas le même préfixe de
source, si les dates de référence diffèrent, ou si les origines de données (observé /
synthétique) diffèrent. Une ligne dont l'un des scores manque reste ``unscored`` avec un
motif explicite (``no_churn_score``, ``no_clv``, ``clv_unavailable:<motif>``), jamais une
valeur de score inventée.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .registry import (
    RISK_VALUE_RULE_VERSION, RISK_VALUE_SEGMENTS, RISK_THRESHOLD,
    risk_value_rule,
)

#: Churn T11 : colonnes minimales (sortie de ``models/churn/score.py``).
CHURN_COLUMNS = ("customer_key", "prediction_at", "probability")
#: CLV T13 KKBox : colonnes minimales (sortie de ``models/clv/kkbox.py``).
CLV_COLUMNS = ("customer_key", "as_of", "revenue_clv", "amount_unit", "data_origin",
               "unavailable_reason")
#: Sources sans segmentation risque / valeur, avec le motif documenté.
UNSUPPORTED_SOURCES = {
    "bank": "no_risk_or_value_scores: TTRS fournit ni churn ni CLV ni devise (contrat CLV v1) ; "
            "segmentation comportementale TTRS indépendante (bank_activity_v1)",
    "amex": "not_applicable: le défaut AmEx est un score de défaut, distinct du churn",
}


def _source_of(key):
    """Préfixe de source d'une clé ``<source>:<identifiant>``."""
    if not isinstance(key, str) or ":" not in key:
        raise ValueError(f"Clé client invalide : {key!r}.")
    return key.split(":", 1)[0]


def _columns(frame, required, name):
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} : colonnes manquantes {missing}.")
    return frame


def _as_date(series, name):
    values = pd.to_datetime(series).dt.tz_localize(None).dt.normalize()
    if values.isna().any():
        raise ValueError(f"{name} : date manquante.")
    return values


def cross_source_refused(churn, clv):
    """Motif de refus si churn et CLV ne sont pas de la même source ou compatibles ; sinon None."""
    churn_source = {_source_of(key) for key in churn["customer_key"]}
    clv_source = {_source_of(key) for key in clv["customer_key"]}
    if len(churn_source) > 1 or len(clv_source) > 1:
        return "plusieurs sources dans une même table"
    if churn_source != clv_source:
        return f"sources différentes : churn {sorted(churn_source)}, CLV {sorted(clv_source)}"
    if "data_origin" in churn.columns and "data_origin" in clv.columns:
        origins = set(churn["data_origin"].dropna()) | set(clv["data_origin"].dropna())
        if len(origins) > 1:
            return f"origines de données différentes : {sorted(origins)}"
    return None


def risk_value_segments(churn, clv, risk_threshold=RISK_THRESHOLD):
    """Croise churn T11 et CLV T13 d'une même source, à la même date de référence.

    ``churn`` : sortie ``models/churn/score.py`` ou tableau minimal (``customer_key``,
    ``prediction_at``, ``probability``, ``data_origin``, éventuellement ``model_version``,
    ``threshold``). ``clv`` : sortie ``models/clv/kkbox.py`` (``customer_key``, ``as_of``,
    ``revenue_clv``, ``amount_unit``, ``data_origin``, ``unavailable_reason``).
    Le seuil de valeur est la médiane des ``revenue_clv`` calculables de ``clv`` (tout le lot) ; une
    CLV égale à la médiane est « valeur faible ».
    Retourne ``(frame, rapport)`` agrégé ; une ligne par clé de churn.
    """
    churn = _columns(churn, CHURN_COLUMNS, "churn")
    clv = _columns(clv, CLV_COLUMNS, "clv")
    source = _source_of(churn["customer_key"].iloc[0]) if len(churn) else None
    if source in UNSUPPORTED_SOURCES:
        raise ValueError(f"Source {source} : {UNSUPPORTED_SOURCES[source]}.")
    refusal = cross_source_refused(churn, clv)
    if refusal:
        raise ValueError(f"Croisement risque / valeur refusé : {refusal}.")
    churn = churn.copy()
    clv = clv.copy()
    churn["prediction_at"] = _as_date(churn["prediction_at"], "churn.prediction_at")
    clv["as_of"] = _as_date(clv["as_of"], "clv.as_of")
    if churn["customer_key"].duplicated().any() or clv["customer_key"].duplicated().any():
        raise ValueError("Clé client dupliquée dans churn ou CLV.")
    dates_churn = set(churn["prediction_at"].unique())
    dates_clv = set(clv["as_of"].unique())
    if dates_churn != dates_clv:
        raise ValueError("Dates de référence incompatibles entre churn et CLV : "
                         f"{sorted(str(d.date()) for d in dates_churn)} contre "
                         f"{sorted(str(d.date()) for d in dates_clv)}.")
    if "data_origin" in churn.columns and "data_origin" in clv.columns:
        churn_origin = set(churn["data_origin"].dropna())
        clv_origin = set(clv["data_origin"].dropna())
        if len(churn_origin | clv_origin) > 1:
            raise ValueError("Origines de données incompatibles entre churn et CLV.")

    computable = pd.to_numeric(clv["revenue_clv"], errors="coerce")[clv["unavailable_reason"].isna()].dropna()
    value_threshold = float(computable.median()) if len(computable) else None

    merged = churn.merge(clv, on="customer_key", how="left", suffixes=("", "_clv"),
                         validate="one_to_one")
    merged["risk_value_rule_version"] = RISK_VALUE_RULE_VERSION
    merged["risk_threshold"] = risk_threshold
    merged["value_threshold"] = np.nan if value_threshold is None else value_threshold
    probability = pd.to_numeric(merged["probability"], errors="coerce")
    revenue = pd.to_numeric(merged.get("revenue_clv"), errors="coerce")
    has_churn = probability.notna() & merged.get("eligibility_reason").isna() \
        if "eligibility_reason" in merged.columns else probability.notna()
    has_value = revenue.notna() & (merged["unavailable_reason"].isna()
                                   if "unavailable_reason" in merged.columns else True)
    high_risk = has_churn & (probability >= risk_threshold)
    above = revenue > (np.inf if value_threshold is None else value_threshold)
    high_value = has_value & above
    reason = pd.Series([None] * len(merged), index=merged.index, dtype="object")
    reason[~has_churn] = "no_churn_score"
    reason[has_churn & ~has_value] = "no_clv"
    unavailable = merged["unavailable_reason"] if "unavailable_reason" in merged.columns else None
    if unavailable is not None:
        mask = (has_churn & ~has_value) & unavailable.notna()
        reason[mask] = "clv_unavailable:" + unavailable[mask].astype(str)
    scored_both = has_churn & has_value
    segment = np.select(
        [~scored_both, high_risk & high_value, high_risk & ~high_value,
         ~high_risk & high_value],
        ["unscored", "high_risk_high_value", "high_risk_low_value", "low_risk_high_value"],
        default="low_risk_low_value")
    merged["segment"] = segment
    merged["segment_reason"] = reason
    merged["risk_class"] = pd.array(
        np.where(has_churn, pd.Series(probability >= risk_threshold).astype("Int8"), 0), dtype="Int8")
    merged.loc[~has_churn, "risk_class"] = pd.NA
    merged["value_class"] = pd.array(
        np.where(has_value, pd.Series(above).astype("Int8"), 0), dtype="Int8")
    merged.loc[~has_value, "value_class"] = pd.NA

    counts = merged["segment"].value_counts().to_dict()
    total = len(merged)
    report = {
        "rule": risk_value_rule(value_threshold, risk_threshold),
        "source": source,
        "data_origin": sorted(set(merged["data_origin"].dropna())) if "data_origin" in merged.columns else None,
        "as_of": sorted(str(date.date()) for date in dates_churn),
        "rows": total,
        "clv_computable": int(len(computable)),
        "scored_both": int((has_churn & has_value).sum()),
        "segments": {name: {"clients": int(counts.get(name, 0)),
                            "share": float(counts.get(name, 0) / total) if total else None}
                     for name in RISK_VALUE_SEGMENTS},
        "reasons": {str(key): int(value) for key, value in
                    merged.loc[merged["segment"] == "unscored", "segment_reason"].value_counts().items()},
        "unsupported_sources": UNSUPPORTED_SOURCES,
    }
    return merged, report


#: Colonnes publiées : la règle, ses entrées et leur provenance, sans les SHAP du churn.
OUTPUT_COLUMNS = ("customer_key", "prediction_at", "segment", "segment_reason", "risk_class", "value_class", "probability",
                  "revenue_clv", "risk_threshold", "value_threshold", "risk_value_rule_version", "model_version",
                  "clv_version", "data_origin")


def run_risk_value(churn_path, clv_path, output_path, report_path, as_of=None):
    """Croise deux fichiers Parquet ; ``as_of`` date une CLV qui n'a pas de colonne de date (Telco)."""
    outputs = [Path(output_path).resolve(), Path(report_path).resolve()]
    if any(path.is_relative_to(Path(__file__).resolve().parents[2]) for path in outputs):
        raise ValueError("Les sorties doivent être stockées hors du dépôt.")
    if any(path.exists() for path in outputs):
        raise ValueError("Choisir de nouveaux fichiers de sortie.")
    churn, clv = pd.read_parquet(churn_path), pd.read_parquet(clv_path)
    if "as_of" not in clv.columns:
        if as_of is None:
            raise ValueError("CLV sans date : indiquer --as-of, la date du calcul.")
        clv = clv.assign(as_of=pd.Timestamp(as_of))
    frame, report = risk_value_segments(churn, clv)
    frame[[name for name in OUTPUT_COLUMNS if name in frame.columns]].to_parquet(outputs[0], index=False)
    outputs[1].write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def assess_source_support(churn=None, clv=None):
    """Diagnostic sans exception : une source peut-elle recevoir des segments risque / valeur ?

    Retourne ``{"supported": bool, "source": ..., "reason": ...}``. Sert au README et au
    rapport pour documenter le résultat par source (TTRS : non ; AmEx : non applicable).
    """
    source = None
    for frame, columns in ((churn, CHURN_COLUMNS), (clv, CLV_COLUMNS)):
        if frame is not None and len(frame) and "customer_key" in frame.columns:
            source = _source_of(frame["customer_key"].iloc[0])
            break
    if source in UNSUPPORTED_SOURCES:
        return {"supported": False, "source": source, "reason": UNSUPPORTED_SOURCES[source]}
    if source is None:
        return {"supported": False, "source": None, "reason": "aucune entrée fournie"}
    if churn is None or clv is None:
        missing = "churn" if churn is None else "clv"
        return {"supported": False, "source": source,
                "reason": f"{missing} indisponible pour la source {source}"}
    refusal = cross_source_refused(_columns(churn, CHURN_COLUMNS, "churn"),
                                   _columns(clv, CLV_COLUMNS, "clv"))
    if refusal:
        return {"supported": False, "source": source, "reason": refusal}
    return {"supported": True, "source": source, "reason": "entrées compatibles (source, date, origine)"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--churn", type=Path, required=True)
    parser.add_argument("--clv", type=Path, required=True)
    parser.add_argument("--as-of", help="Date d'une CLV non datée ; doit être celle du churn.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = run_risk_value(args.churn, args.clv, args.output, args.report, args.as_of)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps({name: item["clients"] for name, item in report["segments"].items()}))


if __name__ == "__main__":
    main()
