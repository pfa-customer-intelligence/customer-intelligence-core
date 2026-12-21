"""T23 - Gestion des campagnes : creation, ciblage par segment, budget et suivi.

Les campagnes ne contactent aucun client : elles declenchent des propositions T21 qui
restent soumises aux controles individuels et a la decision manager T22.
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.agents.retention import campaign as campaign_store
from app.agents.retention.decision import DecisionError
from app.appdb import read_app
from app.core.config import Settings, get_settings
from app.core.security import ROLE_MANAGER, UserContext, get_current_user
from app.gold import SOURCES, allowed_sources

router = APIRouter(prefix="/campaigns", tags=["campaigns"])
SEGMENTS = campaign_store.CAMPAIGN_SEGMENTS

NOT_FOUND = {"code": "not_found", "message": "Ressource introuvable."}


class CampaignCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    source: Literal["telco", "kkbox", "amex", "bank"]
    segment: str = Field(min_length=1, max_length=120)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    owner: str | None = Field(default=None, min_length=1, max_length=200)
    offers: list[str] = Field(default_factory=list, max_length=50)
    budget_amount: float = Field(ge=0, allow_inf_nan=False)


class CampaignUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=200)
    segment: str | None = Field(default=None, min_length=1, max_length=120)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    owner: str | None = Field(default=None, min_length=1, max_length=200)
    offers: list[str] | None = Field(default=None, max_length=50)
    budget_amount: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    status: Literal["brouillon", "active", "cloturee"] | None = None


def require_manager(user: UserContext = Depends(get_current_user)) -> UserContext:
    if ROLE_MANAGER not in user.roles:
        raise HTTPException(403, detail={"code": "forbidden_role", "message": "Role manager requis."})
    return user


def scoped_campaign(db, campaign_id: str, user: UserContext) -> dict:
    campaign = campaign_store.get_campaign(db, campaign_id)
    if campaign is None:
        raise HTTPException(404, detail=NOT_FOUND)
    if "*" not in user.scopes and f"source:{campaign['source']}" not in user.scopes:
        raise HTTPException(404, detail=NOT_FOUND)
    return campaign


def call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except DecisionError as exc:
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc


@router.get("")
def list_campaigns(status: Literal["brouillon", "active", "cloturee"] | None = None,
                  page: int = Query(1, ge=1, le=1_000_000),
                  page_size: int = Query(25, ge=1, le=200),
                  user: UserContext = Depends(require_manager),
                  settings: Settings = Depends(get_settings)):
    sources = allowed_sources(user, None)
    with read_app(settings) as db:
        return campaign_store.list_campaigns(db, sources, status=status, page=page, page_size=page_size)


@router.post("", status_code=201)
def create_campaign(request: CampaignCreate,
                    user: UserContext = Depends(require_manager),
                    settings: Settings = Depends(get_settings)):
    allowed_sources(user, request.source)
    with read_app(settings) as db:
        return call(campaign_store.create_campaign, db, name=request.name, source=request.source,
                    segment=request.segment, budget_amount=request.budget_amount, actor=user.subject,
                    starts_at=request.starts_at, ends_at=request.ends_at, owner=request.owner, offers=request.offers)


@router.get("/offers")
def offers(source: Literal["telco", "kkbox", "amex", "bank"],
           user: UserContext = Depends(require_manager),
           settings: Settings = Depends(get_settings)):
    """Offres du catalogue T16 disponibles pour une source autorisée (cases à cocher des campagnes).

    Réservé au manager ; une source hors périmètre renvoie `403`. Une source sans offre de
    rétention (amex, bank) renvoie une liste vide.
    """
    from models.offers.rules import load_catalog

    allowed_sources(user, source)
    items = [{"offer_id": offer.id, "label": offer.label, "version": offer.version,
              "cost": offer.cost_for(source), "amount_unit": "source"}
             for offer in load_catalog().offers if source in offer.sources]
    return {"source": source, "items": items}


@router.get("/{campaign_id}")
def get_campaign(campaign_id: str,
                 user: UserContext = Depends(require_manager),
                 settings: Settings = Depends(get_settings)):
    with read_app(settings) as db:
        return scoped_campaign(db, campaign_id, user)


@router.patch("/{campaign_id}")
def update_campaign(campaign_id: str, request: CampaignUpdate,
                    user: UserContext = Depends(require_manager),
                    settings: Settings = Depends(get_settings)):
    with read_app(settings) as db:
        scoped_campaign(db, campaign_id, user)
        cleared = frozenset(field for field in ("starts_at", "ends_at")
                            if field in request.model_fields_set and getattr(request, field) is None)
        return call(campaign_store.update_campaign, db, campaign_id, actor=user.subject,
                    name=request.name, segment=request.segment, starts_at=request.starts_at, ends_at=request.ends_at,
                    owner=request.owner, offers=request.offers, budget_amount=request.budget_amount,
                    status=request.status, cleared_dates=cleared)


@router.get("/{campaign_id}/targeting")
def targeting(campaign_id: str,
              user: UserContext = Depends(require_manager),
              settings: Settings = Depends(get_settings)):
    """Clients ciblables par la campagne (source + segment), sans accès direct à Gold."""
    with read_app(settings) as db:
        campaign = scoped_campaign(db, campaign_id, user)
        customers = call(campaign_store.targeted_customers, db, campaign_id)
        return {"campaign_id": campaign_id, "source": campaign["source"],
                "segment": campaign["segment"], "customers": customers,
                "count": len(customers), "is_simulated": True}


@router.post("/{campaign_id}/simulate")
def simulate(campaign_id: str, user: UserContext = Depends(require_manager),
             settings: Settings = Depends(get_settings)):
    """Projection indicative à partir des propositions T21 existantes, sans écriture."""
    with read_app(settings) as db:
        campaign = scoped_campaign(db, campaign_id, user)
        customers = campaign_store.targeted_customers(db, campaign_id)
        return {"campaign_id": campaign_id, "is_simulated": True, "source": campaign["source"],
                "segment": campaign["segment"], "proposal_count": len(customers),
                "indicative_cost": sum(row["cost"] for row in customers),
                "amount_unit": campaign["amount_unit"], "provenance": "retention.proposals (T21)"}


@router.get("/{campaign_id}/proposals")
def proposals(campaign_id: str,
              page: int = Query(1, ge=1, le=1_000_000),
              page_size: int = Query(25, ge=1, le=200),
              user: UserContext = Depends(require_manager),
              settings: Settings = Depends(get_settings)):
    with read_app(settings) as db:
        scoped_campaign(db, campaign_id, user)
        return call(campaign_store.campaign_proposals, db, campaign_id, page=page, page_size=page_size)


@router.post("/{campaign_id}/proposals/{proposal_id}")
def attach_proposal(campaign_id: str, proposal_id: str,
                    user: UserContext = Depends(require_manager),
                    settings: Settings = Depends(get_settings)):
    """Associe une proposition T21 a la campagne (memes controles source/segment)."""
    with read_app(settings) as db:
        scoped_campaign(db, campaign_id, user)
        proposal = db.one("SELECT source FROM retention.proposals WHERE proposal_id=?", (proposal_id,))
        if proposal is None:
            raise HTTPException(404, detail=NOT_FOUND)
        if "*" not in user.scopes and f"source:{proposal['source']}" not in user.scopes:
            raise HTTPException(404, detail=NOT_FOUND)
        return call(campaign_store.attach_campaign, db, proposal_id, campaign_id, user.subject)
