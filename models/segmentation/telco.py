"""Segmentation client Telco par règles déterministes et versionnées (T15).

Les segments sont descriptifs : ils croisent le cycle de vie (ancienneté) et
l'engagement contractuel. Aucune cible n'est utilisée pour l'affectation.
La ``Churn`` observée n'apparaît que dans les profils, à titre descriptif.

Version : ``telco_segmentation_v1``.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .engine import (
    ALGORITHM_VERSION,
    Condition,
    RuleSet,
    SegmentRule,
    assign_segments,
    output_outside_repo,
    validate_frame,
)

SOURCE = "telco"
DATA_ORIGIN = "synthetic"
SEGMENTATION_VERSION = "telco_segmentation_v1"
TENURE_COLUMN = "Tenure in Months"
CONTRACT_COLUMN = "Contract"
TENURE_MIN = 1
TENURE_MAX = 72
VALID_CONTRACTS = ("Month-to-Month", "One Year", "Two Year")

LIFECYCLE = (
    ("nouveau", "Nouveau client", 1, 12),
    ("confirme", "Client confirmé", 13, 48),
    ("fidele", "Client fidèle", 49, 72),
)
CONTRACT_LEVELS = (
    ("flexible", "sans engagement", "Month-to-Month"),
    ("un_an", "engagement 1 an", "One Year"),
    ("deux_ans", "engagement 2 ans", "Two Year"),
)


def _build_rules() -> tuple[SegmentRule, ...]:
    rules = []
    for life_id, life_label, minimum, maximum in LIFECYCLE:
        for contract_id, contract_label, contract_value in CONTRACT_LEVELS:
            rules.append(SegmentRule(
                segment_id=f"telco_{life_id}_{contract_id}",
                label=f"{life_label} — {contract_label}",
                description=(
                    f"{TENURE_COLUMN} entre {minimum} et {maximum} mois inclus et "
                    f"{CONTRACT_COLUMN} = {contract_value}."
                ),
                conditions=(
                    Condition(TENURE_COLUMN, "range", minimum=minimum, maximum=maximum),
                    Condition(CONTRACT_COLUMN, "in", values=(contract_value,)),
                ),
            ))
    return tuple(rules)


RULESET = RuleSet(
    source=SOURCE,
    segmentation_version=SEGMENTATION_VERSION,
    data_origin=DATA_ORIGIN,
    required_columns=(TENURE_COLUMN, CONTRACT_COLUMN),
    rules=_build_rules(),
)

PROFILE_NUMERIC_COLUMNS = (
    "Age",
    "Tenure in Months",
    "Monthly Charge",
    "Avg Monthly GB Download",
    "Number of Dependents",
)
PROFILE_CATEGORICAL_COLUMNS = (
    "Contract",
    "Internet Type",
    "Payment Method",
    "Offer",
    "Partner",
    "Paperless Billing",
    "Senior Citizen",
)
OUTPUT_COLUMNS = [
    "source",
    "customer_key",
    "segment_id",
    "segment_label",
    "rule_rank",
    "segmentation_version",
    "rules_fingerprint",
    "data_origin",
    "unavailable_reason",
]


def read_telco(path: Path) -> pd.DataFrame:
    """Lit ``telco_clean`` en Parquet ou CSV, identifiants et code postal en texte."""
    path = Path(path)
    if path.suffix == ".parquet":
        frame = pd.read_parquet(path)
    elif path.suffix == ".csv":
        frame = pd.read_csv(path, dtype={"Customer ID": str, "Zip Code": str, "customer_key": str, "source": str})
    else:
        raise ValueError("telco_clean doit être un fichier .parquet ou .csv.")
    if frame["source"].isna().any() or not frame["source"].eq(SOURCE).all():
        raise ValueError("telco_clean : la colonne source doit valoir 'telco' pour chaque ligne.")
    return frame


def customer_keys(frame: pd.DataFrame) -> pd.Series:
    """Clé ``telco:<Customer ID>`` ; exige ``source`` et ``customer_key`` (DAT-01)."""
    for column in ("source", "customer_key"):
        if column not in frame.columns:
            raise ValueError(f"telco_clean : colonne {column!r} absente (export T01 conforme attendu).")
    if frame["source"].isna().any() or not frame["source"].eq(SOURCE).all():
        raise ValueError("telco_clean : la colonne source doit valoir 'telco' pour chaque ligne.")
    keys = frame["customer_key"].astype("string")
    if keys.isna().any():
        raise ValueError("telco_clean : clé client manquante.")
    if not keys.str.startswith(f"{SOURCE}:").all():
        raise ValueError("telco_clean : customer_key doit commencer par 'telco:'.")
    if keys.duplicated().any():
        raise ValueError("telco_clean : clé client en double.")
    if "Customer ID" in frame.columns:
        expected = "telco:" + frame["Customer ID"].astype("string")
        if not keys.eq(expected).all():
            raise ValueError("telco_clean : customer_key ne correspond pas à 'telco:<Customer ID>'.")
    return keys


def invalid_reasons(frame: pd.DataFrame) -> pd.Series:
    """Motifs empêchant l'affectation, par ordre de priorité : ancienneté puis contrat."""
    tenure = pd.to_numeric(frame[TENURE_COLUMN], errors="coerce")
    contract = frame[CONTRACT_COLUMN].astype("string").str.strip()
    reason = pd.Series(pd.NA, index=frame.index, dtype="string")
    reason[tenure.isna() | (tenure < TENURE_MIN) | (tenure > TENURE_MAX)] = "invalid_tenure"
    reason[reason.isna() & (contract.isna() | ~contract.isin(VALID_CONTRACTS))] = "invalid_contract"
    return reason


def segment_telco(telco: pd.DataFrame) -> pd.DataFrame:
    """Une ligne par client, triée par ``customer_key``, avec segment ou motif."""
    validate_frame(telco, RULESET)
    frame = telco.reset_index(drop=True)
    keys = customer_keys(frame)
    reasons = invalid_reasons(frame)
    assigned = assign_segments(frame, RULESET, keys, reasons)
    return assigned[OUTPUT_COLUMNS]


def _as_number(value) -> float | None:
    if value is None or pd.isna(value):
        return None
    number = float(value)
    return None if np.isnan(number) else round(number, 4)


def _numeric_profile(series: pd.Series) -> dict:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return {"count": 0, "mean": None, "median": None, "min": None, "max": None}
    return {
        "count": int(values.size),
        "mean": _as_number(values.mean()),
        "median": _as_number(values.median()),
        "min": _as_number(values.min()),
        "max": _as_number(values.max()),
    }


def _categorical_profile(series: pd.Series) -> dict:
    values = series.astype("string").str.strip()
    counts = values.fillna("(manquant)").value_counts()
    total = int(counts.sum())
    ordered = sorted(counts.items(), key=lambda item: (-int(item[1]), str(item[0])))
    return {
        "count": total,
        "categories": [
            {"value": str(value), "rows": int(rows), "share": round(int(rows) / total, 4) if total else None}
            for value, rows in ordered
        ],
    }


def build_profiles(telco: pd.DataFrame, segments: pd.DataFrame) -> dict:
    """Profils agrégés par segment, calculés à partir des sorties d'affectation."""
    frame = telco.reset_index(drop=True)
    keys = customer_keys(frame)
    frame = frame.assign(customer_key=keys.to_numpy())
    if len(segments) != len(frame):
        raise ValueError("Le nombre de lignes de segmentation diffère de l'entrée Telco.")
    if set(segments["customer_key"]) != set(frame["customer_key"]):
        raise ValueError("Les clés de segmentation ne correspondent pas à l'entrée Telco.")
    if segments["customer_key"].duplicated().any() or frame["customer_key"].duplicated().any():
        raise ValueError("Clé client en double dans les entrées de profils.")

    merged = frame.merge(
        segments[["customer_key", "segment_id", "segment_label", "unavailable_reason"]],
        on="customer_key",
        how="inner",
        validate="one_to_one",
    )
    assigned = merged.loc[merged["segment_id"].notna()]
    unassigned = merged.loc[merged["segment_id"].isna()]
    total_assigned = int(len(assigned))
    reason_counts = unassigned["unavailable_reason"].fillna("(non renseigné)").value_counts()

    segment_profiles = []
    for rule in RULESET.rules:
        part = assigned.loc[assigned["segment_id"] == rule.segment_id]
        numeric = {}
        for column in PROFILE_NUMERIC_COLUMNS:
            if column in part.columns:
                numeric[column] = _numeric_profile(part[column])
        categorical = {}
        for column in PROFILE_CATEGORICAL_COLUMNS:
            if column in part.columns:
                categorical[column] = _categorical_profile(part[column])
        outcome = None
        if "Churn" in part.columns and len(part):
            churn = pd.to_numeric(part["Churn"], errors="coerce")
            valid_churn = churn.dropna()
            outcome = {
                "column": "Churn",
                "rows": int(valid_churn.size),
                "churn_rows": int((valid_churn == 1).sum()),
                "churn_rate": round(float((valid_churn == 1).mean()), 4) if len(valid_churn) else None,
                "usage": "descriptif uniquement, jamais utilisé pour l'affectation",
            }
        segment_profiles.append({
            "segment_id": rule.segment_id,
            "segment_label": rule.label,
            "definition": rule.description,
            "conditions": [condition.to_dict() for condition in rule.conditions],
            "rows": int(len(part)),
            "share_of_assigned": round(len(part) / total_assigned, 4) if total_assigned else None,
            "numeric": numeric,
            "categorical": categorical,
            "outcome": outcome,
        })

    return {
        "source": SOURCE,
        "data_origin": DATA_ORIGIN,
        "algorithm_version": ALGORITHM_VERSION,
        "segmentation_version": SEGMENTATION_VERSION,
        "rules_fingerprint": RULESET.fingerprint(),
        "rows_total": int(len(merged)),
        "rows_assigned": total_assigned,
        "rows_unassigned": int(len(unassigned)),
        "unassigned_by_reason": {str(k): int(v) for k, v in sorted(reason_counts.items())},
        "segment_count": len(segment_profiles),
        "segments": segment_profiles,
        "notes": [
            "Segments descriptifs Telco (données synthétiques) ; aucune jointure entre sources.",
            "Churn observé : information de profil uniquement, non utilisée pour l'affectation.",
            "Statistiques numériques arrondies à 4 décimales ; parts arrondies à 4 décimales.",
        ],
    }


def _top_category(profile: dict, column: str) -> str:
    categories = profile.get("categorical", {}).get(column, {}).get("categories", [])
    if not categories:
        return "—"
    top = categories[0]
    return f"{top['value']} ({top['share']:.1%})" if top["share"] is not None else str(top["value"])


def render_markdown(profiles: dict) -> str:
    """Rendu Markdown lisible des profils (généré, jamais édité à la main)."""
    lines = [
        "# Profils de segmentation Telco — T15",
        "",
        f"- Source : `{profiles['source']}` ; origine : `{profiles['data_origin']}`.",
        f"- Version de segmentation : `{profiles['segmentation_version']}` "
        f"(algorithme `{profiles['algorithm_version']}`).",
        f"- Empreinte des règles : `{profiles['rules_fingerprint']}`.",
        f"- Lignes : {profiles['rows_total']} ; affectées : {profiles['rows_assigned']} ; "
        f"non affectées : {profiles['rows_unassigned']}.",
        "",
        "## Conditions d'affectation",
        "",
        "Les règles sont testées dans l'ordre ; la première qui correspond affecte le segment.",
        "",
        "| Rang | Segment | Libellé | Conditions |",
        "| ---: | --- | --- | --- |",
    ]
    for rank, rule in enumerate(RULESET.rules, start=1):
        lines.append(f"| {rank} | `{rule.segment_id}` | {rule.label} | {rule.describe()} |")

    lines.extend([
        "",
        "## Profils par segment",
        "",
        "| Segment | Effectif | Part | Ancienneté moy. (mois) | Facture moy. | Type Internet principal | Paiement principal | Taux de churn observé* |",
        "| --- | ---: | ---: | ---: | ---: | --- | --- | ---: |",
    ])
    for segment in profiles["segments"]:
        tenure = segment["numeric"].get("Tenure in Months", {}).get("mean")
        charge = segment["numeric"].get("Monthly Charge", {}).get("mean")
        churn_rate = segment["outcome"]["churn_rate"] if segment["outcome"] else None
        share = segment["share_of_assigned"]
        rate = "—" if churn_rate is None else f"{churn_rate:.1%}"
        lines.append(
            f"| `{segment['segment_id']}` | {segment['rows']} | "
            f"{share:.1%} | {tenure if tenure is not None else '—'} | "
            f"{charge if charge is not None else '—'} | "
            f"{_top_category(segment, 'Internet Type')} | "
            f"{_top_category(segment, 'Payment Method')} | {rate} |"
        )

    lines.extend([
        "",
        "\\* `Churn` est une information de profil observée, jamais utilisée pour l'affectation.",
        "",
        "## Profils détaillés",
        "",
    ])
    for segment in profiles["segments"]:
        lines.append(f"### `{segment['segment_id']}` — {segment['segment_label']}")
        lines.append("")
        lines.append(f"- Définition : {segment['definition']}")
        lines.append(f"- Effectif : {segment['rows']} ({segment['share_of_assigned']:.1%})")
        numeric_parts = []
        for name in ("Tenure in Months", "Monthly Charge", "Age", "Avg Monthly GB Download"):
            stats = segment["numeric"].get(name)
            if stats and stats["mean"] is not None:
                numeric_parts.append(f"{name} : moyenne {stats['mean']}, médiane {stats['median']}")
        if numeric_parts:
            lines.append("- Numérique : " + " ; ".join(numeric_parts) + ".")
        for name in ("Internet Type", "Payment Method", "Offer", "Partner", "Paperless Billing", "Senior Citizen"):
            categories = segment["categorical"].get(name, {}).get("categories", [])
            if categories:
                rendered = ", ".join(
                    f"{item['value']} ({item['rows']}, {item['share']:.1%})" for item in categories[:4]
                )
                lines.append(f"- {name} : {rendered}.")
        if segment["outcome"]:
            lines.append(
                f"- Churn observé (descriptif) : {segment['outcome']['churn_rows']} / "
                f"{segment['outcome']['rows']} ({segment['outcome']['churn_rate']:.1%})."
            )
        lines.append("")

    if profiles["unassigned_by_reason"]:
        lines.extend(["## Clients non affectés", "", "| Motif | Effectif |", "| --- | ---: |"])
        for reason, count in profiles["unassigned_by_reason"].items():
            lines.append(f"| `{reason}` | {count} |")
        lines.append("")
    else:
        lines.extend(["## Clients non affectés", "", "Aucun : tous les clients ont reçu un segment.", ""])
    return "\n".join(lines)


def run_segmentation(telco_path: Path, output_dir: Path) -> dict:
    """Chaîne complète : lecture, affectation, profils et exports hors dépôt."""
    output = output_outside_repo(output_dir)
    if output.exists():
        raise ValueError("Choisir un nouveau dossier de sortie.")
    telco = read_telco(telco_path)
    segments = segment_telco(telco)
    profiles = build_profiles(telco, segments)
    output.mkdir(parents=True)
    segments.to_parquet(output / "telco_segments.parquet", index=False)
    (output / "telco_profiles.json").write_text(
        json.dumps(profiles, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (output / "telco_profiles.md").write_text(render_markdown(profiles), encoding="utf-8")
    return profiles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telco", type=Path, required=True, help="telco_clean.csv ou .parquet (hors dépôt).")
    parser.add_argument("--output-dir", type=Path, required=True, help="Nouveau dossier de sortie, hors dépôt.")
    args = parser.parse_args()
    try:
        profiles = run_segmentation(args.telco, args.output_dir)
    except ValueError as error:
        parser.error(str(error))
    print(f"Segmentation {profiles['segmentation_version']} : {profiles['rows_total']} clients, "
          f"{profiles['rows_assigned']} affectés, {profiles['rows_unassigned']} non affectés.")
    print(f"Empreinte des règles : {profiles['rules_fingerprint']}")


if __name__ == "__main__":
    main()
