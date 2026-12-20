"""Consultation des clients des sources autorisées (T18)."""

from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.security import UserContext, require_roles, ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER
from app.core.config import Settings
from app.customer_read import customer_detail, list_customers as read_customers
from app.gold import SOURCES, allowed_sources, get_gold_settings, read_gold

router = APIRouter(prefix="/customers", tags=["customers"])
Source = Literal["telco", "kkbox", "amex", "bank"]
Origin = Literal["observed", "synthetic", "replayed"]


@router.get("")
def list_customers(
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=200),
    source: Source | None = None,
    q: str | None = Query(None, max_length=200),
    origin: Origin | None = None,
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
    settings: Settings = Depends(get_gold_settings),
):
    sources = allowed_sources(user, source)
    with read_gold(settings) as db:
        return read_customers(db, sources, settings, search=q.strip() if q else None, origin=origin,
                              page=page, page_size=page_size)


@router.get("/{customer_id:path}")
def get_customer(
    customer_id: str,
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
    settings: Settings = Depends(get_gold_settings),
):
    source, separator, identifier = customer_id.partition(":")
    if source not in SOURCES or not separator or not identifier or len(customer_id) > 512:
        raise HTTPException(422, detail={"code": "invalid_customer_key", "message": "Clé client préfixée requise."})
    allowed_sources(user, source)
    with read_gold(settings) as db:
        return customer_detail(db, source, customer_id, settings)
