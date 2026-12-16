"""Moteur de segmentation par règles ordonnées, déterministes et versionnées."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd

ALGORITHM_VERSION = "regles_ordonnees_v1"
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def output_outside_repo(path: Path) -> Path:
    """Refuse toute sortie à l'intérieur du dépôt Git."""
    resolved = Path(path).resolve()
    if resolved.is_relative_to(REPOSITORY_ROOT):
        raise ValueError("Les artefacts doivent être stockés hors du dépôt.")
    return resolved


@dataclass(frozen=True)
class Condition:
    """Condition atomique appliquée à une colonne.

    - ``range`` : valeur numérique entre ``minimum`` et ``maximum``, bornes incluses ;
    - ``in`` : valeur appartenant à ``values``.
    Une valeur manquante ne satisfait jamais la condition.
    """

    column: str
    kind: str
    minimum: float | int | None = None
    maximum: float | int | None = None
    values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in {"range", "in"}:
            raise ValueError(f"Type de condition inconnu : {self.kind!r}.")
        if self.kind == "range":
            if self.minimum is None and self.maximum is None:
                raise ValueError("Une condition range doit avoir au moins une borne.")
            if self.values:
                raise ValueError("Une condition range ne prend pas de valeurs.")
        elif not self.values:
            raise ValueError("Une condition in doit avoir au moins une valeur.")

    def to_dict(self) -> dict:
        if self.kind == "range":
            return {"kind": "range", "column": self.column, "minimum": self.minimum, "maximum": self.maximum}
        return {"kind": "in", "column": self.column, "values": list(self.values)}

    def describe(self) -> str:
        if self.kind == "range":
            if self.minimum is not None and self.maximum is not None:
                return f"{self.column} entre {self.minimum:g} et {self.maximum:g} inclus"
            if self.minimum is not None:
                return f"{self.column} >= {self.minimum:g}"
            return f"{self.column} <= {self.maximum:g}"
        return f"{self.column} dans {{{', '.join(self.values)}}}"

    def mask(self, frame: pd.DataFrame) -> pd.Series:
        if self.column not in frame.columns:
            raise ValueError(f"Colonne requise absente : {self.column!r}.")
        series = frame[self.column]
        if self.kind == "range":
            values = pd.to_numeric(series, errors="coerce")
            result = pd.Series(True, index=frame.index)
            if self.minimum is not None:
                result &= values >= self.minimum
            if self.maximum is not None:
                result &= values <= self.maximum
            return result.fillna(False)
        return series.isin(self.values).fillna(False)


@dataclass(frozen=True)
class SegmentRule:
    """Règle ordonnée affectant un segment lorsqu'elle est la première à correspondre."""

    segment_id: str
    label: str
    description: str
    conditions: tuple[Condition, ...]

    def __post_init__(self) -> None:
        if not self.segment_id or not self.label or not self.conditions:
            raise ValueError("Chaque règle doit avoir un identifiant, un libellé et au moins une condition.")

    def to_dict(self) -> dict:
        return {
            "segment_id": self.segment_id,
            "label": self.label,
            "description": self.description,
            "conditions": [condition.to_dict() for condition in self.conditions],
        }

    def describe(self) -> str:
        return " ET ".join(condition.describe() for condition in self.conditions)

    def mask(self, frame: pd.DataFrame) -> pd.Series:
        result = pd.Series(True, index=frame.index)
        for condition in self.conditions:
            result &= condition.mask(frame)
        return result


@dataclass(frozen=True)
class RuleSet:
    """Jeu de règles versionné pour une source ; l'empreinte couvre tout le contenu."""

    source: str
    segmentation_version: str
    data_origin: str
    required_columns: tuple[str, ...]
    rules: tuple[SegmentRule, ...]

    def __post_init__(self) -> None:
        if not self.rules:
            raise ValueError("Le jeu de règles ne peut pas être vide.")
        ids = [rule.segment_id for rule in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError("Les identifiants de segment doivent être uniques.")

    def payload(self) -> dict:
        return {
            "algorithm_version": ALGORITHM_VERSION,
            "source": self.source,
            "segmentation_version": self.segmentation_version,
            "data_origin": self.data_origin,
            "required_columns": list(self.required_columns),
            "rules": [rule.to_dict() for rule in self.rules],
        }

    def fingerprint(self) -> str:
        canonical = json.dumps(self.payload(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_frame(frame: pd.DataFrame, ruleset: RuleSet) -> None:
    missing = [name for name in ruleset.required_columns if name not in frame.columns]
    if missing:
        raise ValueError(f"Colonnes requises absentes : {missing}.")


def assign_segments(
    frame: pd.DataFrame,
    ruleset: RuleSet,
    customer_keys: Iterable[str],
    invalid_reasons: pd.Series | None = None,
) -> pd.DataFrame:
    """Affecte au plus un segment par client, selon l'ordre des règles.

    `invalid_reasons` permet à la source de qualifier une ligne avant l'évaluation des
    règles (par exemple ``invalid_tenure``). Une ligne valide sans règle correspondante
    reçoit ``no_matching_rule`` ; un segment ou un motif n'est jamais inventé.
    """
    validate_frame(frame, ruleset)
    keys = pd.Series(list(customer_keys), index=frame.index, dtype="string")
    if len(keys) != len(frame):
        raise ValueError("Le nombre de clés client diffère du nombre de lignes.")
    if keys.isna().any() or not keys.str.startswith(f"{ruleset.source}:").all():
        raise ValueError(f"Chaque clé client doit être renseignée et commencer par {ruleset.source + ':'!r}.")
    if keys.duplicated().any():
        raise ValueError("Clé client en double : une seule ligne par client est attendue.")

    if invalid_reasons is None:
        reasons = pd.Series(pd.NA, index=frame.index, dtype="string")
    else:
        reasons = invalid_reasons.reindex(frame.index).astype("string")
    segment_ids = pd.Series(pd.NA, index=frame.index, dtype="string")
    segment_labels = pd.Series(pd.NA, index=frame.index, dtype="object")
    rule_ranks = pd.Series(pd.NA, index=frame.index, dtype="Int64")

    available = reasons.isna()
    for rank, rule in enumerate(ruleset.rules, start=1):
        matched = available & rule.mask(frame)
        segment_ids.loc[matched] = rule.segment_id
        segment_labels.loc[matched] = rule.label
        rule_ranks.loc[matched] = rank
        available &= ~matched

    no_rule = reasons.isna() & segment_ids.isna()
    reasons.loc[no_rule] = "no_matching_rule"

    output = pd.DataFrame({
        "source": ruleset.source,
        "customer_key": keys,
        "segment_id": segment_ids,
        "segment_label": segment_labels,
        "rule_rank": rule_ranks,
        "segmentation_version": ruleset.segmentation_version,
        "rules_fingerprint": ruleset.fingerprint(),
        "data_origin": ruleset.data_origin,
        "unavailable_reason": reasons,
    })
    return output.sort_values("customer_key", kind="stable").reset_index(drop=True)
