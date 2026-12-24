"""T24 - Centre d'alertes internes (calcul a la demande, regles versionnees)."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.alerts_read import (RULE_MAP, RULE_VERSION, RULES_FINGERPRINT, build_alerts, filter_alerts,
                             paginate, rule_definitions)
from app.appdb import read_app
from app.core.config import Settings, get_settings
from app.core.security import ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER, UserContext, require_roles
from app.gold import allowed_sources, read_gold

router = APIRouter(prefix="/alerts", tags=["alerts"])
READER = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN))
Source = Literal["telco", "kkbox", "amex", "bank"]
Severity = Literal["haute", "moyenne", "basse"]


@router.get("/rules")
def list_rules(user: UserContext = READER) -> dict:
    return {"rule_version": RULE_VERSION, "rule_fingerprint": RULES_FINGERPRINT,
            "rules": rule_definitions()}


@router.get("")
def list_alerts(
    source: Source | None = None,
    severity: Severity | None = None,
    rule: str | None = Query(None, max_length=80),
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=200),
    user: UserContext = READER,
    settings: Settings = Depends(get_settings),
) -> dict:
    """Alertes calculees depuis les etats persistés, dans le perimetre des sources autorisees."""
    if rule is not None and rule not in RULE_MAP:
        raise HTTPException(422, detail={"code": "invalid_rule", "message": "Règle d'alerte inconnue."})
    sources = allowed_sources(user, source)
    with read_gold(settings) as gold_db, read_app(settings) as app_db:
        alerts = build_alerts(gold_db, app_db, settings, sources)
    filtered = filter_alerts(alerts, source=None, severity=severity, rule=rule)
    result = paginate(filtered, page=page, page_size=page_size)
    result["meta"].update({"rule_version": RULE_VERSION, "rule_fingerprint": RULES_FINGERPRINT,
                           "sources": sources})
    return result
