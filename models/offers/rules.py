"""Catalogue et règles versionnés du moteur d'offres (T16).

Aucune règle n'est modifiable silencieusement : toute exécution porte la version
des règles, la version du catalogue et une empreinte deterministe calculée sur
le contenu. Les hypothèses d'efficacité des offres sont explicitement simulées.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

SCHEMA_VERSION = "offers_rules_v1"
CATALOG_SCHEMA_VERSION = "offers_catalog_v1"
RULES_VERSION = "offers_rules_v1"
CATALOG_VERSION = "offers_catalog_v1"

#: Segments T15 ``risk_value_v1`` (``models/segmentation/registry.py``).
RISK_VALUE_SEGMENTS = (
    "high_risk_high_value",
    "high_risk_low_value",
    "low_risk_high_value",
    "low_risk_low_value",
    "unscored",
)

DEFAULT_RULES_PATH = Path(__file__).with_name("rules.json")
DEFAULT_CATALOG_PATH = Path(__file__).with_name("catalog.json")


def canonical_json(value: Any) -> str:
    """Sérialisation canonique, stable pour les empreintes."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def fingerprint(value: Any) -> str:
    """Empreinte SHA-256 d'une structure canonique."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def parse_date(value: Any, field: str) -> date:
    """Accepte une date ISO ou un horodatage ISO en conservant le jour."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError(f"{field} doit être une date ISO (AAAA-MM-JJ), reçu: {value!r}") from exc


def _optional_date(value: Any, field: str) -> date | None:
    if value is None or value == "":
        return None
    return parse_date(value, field)


def _optional_float(value: Any, field: str) -> float | None:
    if value is None or value == "":
        return None
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} doit être fini")
    return number


def _required_float(value: Any, field: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} doit être fini")
    return number


def _pair(values: Any, field: str) -> tuple[float, float]:
    if not isinstance(values, (list, tuple)) or len(values) != 2:
        raise ValueError(f"{field} doit être une paire [minimum, maximum]")
    low = _required_float(values[0], f"{field}[0]")
    high = _required_float(values[1], f"{field}[1]")
    if high < low:
        raise ValueError(f"{field}: le maximum doit être >= au minimum")
    return low, high


def _per_source(value: Any, field: str) -> dict[str, Any]:
    """Valeurs définies par source, dans l'unité de chaque source (jamais une valeur commune)."""
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f"{field} doit être défini par source, ex. {{\"telco\": ..., \"kkbox\": ...}}")
    parsed = {str(key).strip(): item for key, item in value.items()}
    if any(not key for key in parsed):
        raise ValueError(f"{field}: source vide")
    return parsed


def _tuple_str(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items = (value,)
    else:
        items = tuple(value)
    cleaned = tuple(str(item).strip() for item in items if str(item).strip())
    if not cleaned and value not in (None, (), []):
        raise ValueError(f"{field} doit contenir au moins une valeur")
    return cleaned


@dataclass(frozen=True)
class RankingRules:
    """Formule de classement explicite et versionnée."""

    weights: Mapping[str, float]
    risk_bounds: tuple[float, float]
    value_bounds: Mapping[str, tuple[float, float]]
    cost_bounds: Mapping[str, tuple[float, float]]
    round_digits: int = 6

    def bounds_for(self, field: str, source: str) -> tuple[float, float]:
        """Bornes ``value_bounds`` ou ``cost_bounds`` d'une source ; absence = refus explicite."""
        per_source = getattr(self, field)
        if source not in per_source:
            raise ValueError(f"{field} non défini pour la source {source!r}")
        return per_source[source]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "RankingRules":
        weights = dict(raw.get("weights", {}))
        expected = {"risk", "value", "cost"}
        if set(weights) != expected:
            raise ValueError(f"weights doit contenir exactement {sorted(expected)}")
        parsed_weights = {key: _required_float(weights[key], f"weights.{key}") for key in expected}
        if any(value < 0 for value in parsed_weights.values()):
            raise ValueError("Les poids de classement ne peuvent pas être négatifs")
        if sum(parsed_weights.values()) <= 0:
            raise ValueError("La somme des poids de classement doit être strictement positive")

        def per_source_bounds(field: str) -> dict[str, tuple[float, float]]:
            return {
                source: _pair(values, f"{field}.{source}")
                for source, values in _per_source(raw.get(field), field).items()
            }

        round_digits = int(raw.get("round_digits", 6))
        if not 0 <= round_digits <= 12:
            raise ValueError("round_digits doit être compris entre 0 et 12")
        return cls(
            weights=parsed_weights,
            risk_bounds=_pair(raw.get("risk_bounds"), "risk_bounds"),
            value_bounds=per_source_bounds("value_bounds"),
            cost_bounds=per_source_bounds("cost_bounds"),
            round_digits=round_digits,
        )


@dataclass(frozen=True)
class Rules:
    """Règles globales du moteur."""

    schema_version: str
    rules_version: str
    ranking: RankingRules
    eligibility_defaults: Mapping[str, int]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Rules":
        schema_version = str(raw.get("schema_version", ""))
        if schema_version != SCHEMA_VERSION:
            raise ValueError(f"schema_version attendu: {SCHEMA_VERSION}, reçu: {schema_version!r}")
        rules_version = str(raw.get("rules_version", "")).strip()
        if not rules_version:
            raise ValueError("rules_version est obligatoire")
        defaults = dict(raw.get("eligibility_defaults", {}))
        parsed_defaults = {
            key: int(value)
            for key, value in defaults.items()
            if key in {"max_score_age_days", "min_days_since_last_action"}
        }
        if parsed_defaults.get("max_score_age_days", 1) < 1:
            raise ValueError("max_score_age_days doit être >= 1")
        if parsed_defaults.get("min_days_since_last_action", 0) < 0:
            raise ValueError("min_days_since_last_action doit être >= 0")
        return cls(
            schema_version=schema_version,
            rules_version=rules_version,
            ranking=RankingRules.from_dict(raw.get("ranking", {})),
            eligibility_defaults=parsed_defaults,
        )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Offer:
    """Une version d'offre du catalogue (NBO-01)."""

    id: str
    label: str
    version: str
    valid_from: date
    valid_until: date
    sources: tuple[str, ...]
    cost: Mapping[str, float]
    currency: str
    hypothetical_retention_lift: float
    assumption: str
    churn_min: float | None = None
    churn_max: float | None = None
    clv_min: Mapping[str, float] | None = None
    segments: tuple[str, ...] = ()
    active_required: bool = True
    exclude_in_progress: bool = True
    min_days_since_last_action: int | None = None
    max_score_age_days: int | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Offer":
        offer_id = str(raw.get("id", "")).strip()
        if not offer_id:
            raise ValueError("L'offre doit avoir un id")
        valid_from = parse_date(raw.get("valid_from"), "valid_from")
        valid_until = parse_date(raw.get("valid_until"), "valid_until")
        if valid_until < valid_from:
            raise ValueError(f"Offre {offer_id}: valid_until doit être >= valid_from")
        sources = _tuple_str(raw.get("sources"), "sources")
        if not sources:
            raise ValueError(f"Offre {offer_id}: au moins une source est requise")
        cost = {
            source: _required_float(value, f"cost.{source}")
            for source, value in _per_source(raw.get("cost"), "cost").items()
        }
        negative = sorted(source for source, value in cost.items() if value < 0)
        if negative:
            raise ValueError(f"Offre {offer_id}: cost doit être >= 0 (sources {negative})")
        currency = str(raw.get("currency", "")).strip()
        if currency != "source":
            raise ValueError(
                f"Offre {offer_id}: seule la devise 'source' est autorisée "
                "afin d'éviter une conversion implicite"
            )
        lift = _required_float(raw.get("hypothetical_retention_lift"), "hypothetical_retention_lift")
        if not 0 <= lift <= 1:
            raise ValueError("hypothetical_retention_lift doit être dans [0, 1]")
        assumption = str(raw.get("assumption", "")).strip()
        if not assumption:
            raise ValueError("Une hypothèse d'efficacité simulée doit être déclarée")

        conditions = dict(raw.get("conditions", {}))
        clv_min = None
        if conditions.get("clv_min") is not None:
            clv_min = {
                source: _required_float(value, f"clv_min.{source}")
                for source, value in _per_source(conditions["clv_min"], "clv_min").items()
            }
            missing = sorted(set(sources) - set(clv_min))
            if missing:
                raise ValueError(f"Offre {offer_id}: clv_min manquant pour les sources {missing}")
        segments = _tuple_str(conditions.get("segments"), "segments")
        unknown = sorted(set(segments) - set(RISK_VALUE_SEGMENTS))
        if unknown:
            raise ValueError(
                f"Offre {offer_id}: segments inconnus {unknown} (attendus: segments T15 risk_value_v1)"
            )
        min_days = conditions.get("min_days_since_last_action")
        max_age = conditions.get("max_score_age_days")
        return cls(
            id=offer_id,
            label=str(raw.get("label", offer_id)).strip() or offer_id,
            version=str(raw.get("version", "")).strip() or "v1",
            valid_from=valid_from,
            valid_until=valid_until,
            sources=sources,
            cost=cost,
            currency=currency,
            hypothetical_retention_lift=lift,
            assumption=assumption,
            churn_min=_optional_float(conditions.get("churn_min"), "churn_min"),
            churn_max=_optional_float(conditions.get("churn_max"), "churn_max"),
            clv_min=clv_min,
            segments=segments,
            active_required=bool(conditions.get("active_required", True)),
            exclude_in_progress=bool(conditions.get("exclude_in_progress", True)),
            min_days_since_last_action=None if min_days in (None, "") else int(min_days),
            max_score_age_days=None if max_age in (None, "") else int(max_age),
        )

    def cost_for(self, source: str) -> float | None:
        """Coût de l'offre dans l'unité de ``source`` ; ``None`` s'il n'est pas défini."""
        return self.cost.get(source)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Catalog:
    """Catalogue versionné des offres."""

    schema_version: str
    catalog_version: str
    effective_from: date
    offers: tuple[Offer, ...]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Catalog":
        schema_version = str(raw.get("schema_version", ""))
        if schema_version != CATALOG_SCHEMA_VERSION:
            raise ValueError(
                f"schema_version attendu: {CATALOG_SCHEMA_VERSION}, reçu: {schema_version!r}"
            )
        catalog_version = str(raw.get("catalog_version", "")).strip()
        if not catalog_version:
            raise ValueError("catalog_version est obligatoire")
        offers = tuple(Offer.from_dict(item) for item in raw.get("offers", []))
        if not offers:
            raise ValueError("Le catalogue doit contenir au moins une offre")
        identifiers = [offer.id for offer in offers]
        duplicates = sorted({item for item in identifiers if identifiers.count(item) > 1})
        if duplicates:
            raise ValueError(f"Identifiants d'offres dupliqués: {duplicates}")
        return cls(
            schema_version=schema_version,
            catalog_version=catalog_version,
            effective_from=parse_date(raw.get("effective_from"), "effective_from"),
            offers=offers,
        )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} doit contenir un objet JSON")
    return raw


def load_rules(path: str | Path | None = None) -> Rules:
    """Charge et valide les règles depuis un fichier JSON."""
    target = Path(path) if path is not None else DEFAULT_RULES_PATH
    return Rules.from_dict(_read_json(target))


def load_catalog(path: str | Path | None = None) -> Catalog:
    """Charge et valide le catalogue depuis un fichier JSON."""
    target = Path(path) if path is not None else DEFAULT_CATALOG_PATH
    return Catalog.from_dict(_read_json(target))


def rules_fingerprint(rules: Rules, catalog: Catalog) -> str:
    """Empreinte unique des règles + catalogue pour une exécution."""
    return fingerprint(
        {
            "rules": rules.as_dict(),
            "catalog": catalog.as_dict(),
        }
    )
