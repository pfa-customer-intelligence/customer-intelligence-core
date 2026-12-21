"""T22 - Validation humaine et CRM : decision manager, engagements, tickets et suivi.

Le manager explicite est exige : admin seul ne peut pas decider. Le perimetre
source:<x> est controle cote serveur. Aucune route ne contacte un client reel.
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.agents.retention import decision as decision_store
from app.agents.retention.decision import DecisionError
from app.appdb import read_app
from app.core.config import Settings, get_settings
from app.core.security import ROLE_MANAGER, UserContext, get_current_user
from app.gold import allowed_sources

router = APIRouter(tags=["crm"])

NOT_FOUND = {"code": "not_found", "message": "Ressource introuvable."}


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approuvee", "refusee", "a_reexaminer"]
    proposal_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_version: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=1000)
    offer_id: str | None = None
    justification: str | None = Field(default=None, max_length=3000)
    texte_commercial: str | None = Field(default=None, max_length=2000)


class TicketUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str | None = Field(default=None, max_length=200, pattern=r"\S")
    due_at: datetime | None = None
    priority: Literal["basse", "moyenne", "haute"] | None = None
    status: Literal["ouvert", "en_cours", "clos"] | None = None
    comment: str | None = Field(default=None, max_length=2000)


class ContactResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str = Field(min_length=2, max_length=120)
    comment: str | None = Field(default=None, max_length=2000)


class BudgetCapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cap_amount: float = Field(ge=0, allow_inf_nan=False)


class RecoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str | None = Field(default=None, max_length=200, pattern=r"\S")
    due_at: datetime | None = None
    priority: Literal["basse", "moyenne", "haute"] | None = None


def require_manager(user: UserContext = Depends(get_current_user)) -> UserContext:
    """Role manager explicite : admin seul ne peut pas decider (T22)."""
    if ROLE_MANAGER not in user.roles:
        raise HTTPException(403, detail={"code": "forbidden_role", "message": "Role manager requis pour decider."})
    return user


def scoped_proposal(db, proposal_id: str, user: UserContext) -> dict:
    from app.agents.retention import store

    proposal = store.get_proposal(db, proposal_id)
    if proposal is None:
        raise HTTPException(404, detail=NOT_FOUND)
    if "*" not in user.scopes and f"source:{proposal['source']}" not in user.scopes:
        raise HTTPException(404, detail=NOT_FOUND)
    return proposal


def scoped_ticket(db, ticket_id: str, user: UserContext) -> dict:
    ticket = decision_store.ticket_detail(db, ticket_id)
    if ticket is None:
        raise HTTPException(404, detail=NOT_FOUND)
    if "*" not in user.scopes and f"source:{ticket['source']}" not in user.scopes:
        raise HTTPException(404, detail=NOT_FOUND)
    return ticket


def call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except DecisionError as exc:
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc


@router.post("/retention/proposals/{proposal_id}/decision")
def decide(proposal_id: str, request: DecisionRequest,
           user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Decision manager : approbation, refus ou demande de reexamen, avec engagement atomique."""
    with read_app(settings) as db:
        proposal = scoped_proposal(db, proposal_id, user)
        result = call(decision_store.decide, db, proposal_id, decision=request.decision,
                      expected_version=request.proposal_version, actor=user.subject, reason=request.reason)
        if result["decision"] == "approved" and result["ticket_id"] is None:
            try:
                ticket = decision_store.ensure_ticket(db, proposal_id, actor=user.subject)
                result["ticket_id"] = ticket["ticket_id"]
            except Exception:
                decision_store.record_ticket_failure(db, proposal_id, "ticket_creation_failed", actor=user.subject)
                result["ticket_error"] = "ticket_creation_failed"
        result["source"] = proposal["source"]
        return result


@router.post("/retention/proposals/{proposal_id}/revisions")
def revise(proposal_id: str, request: RevisionRequest,
           user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Modification substantielle : nouvelle version, nouvel accord requis."""
    with read_app(settings) as db:
        scoped_proposal(db, proposal_id, user)
        return call(decision_store.revise, db, proposal_id, expected_version=request.proposal_version,
                    actor=user.subject, reason=request.reason, offer_id=request.offer_id,
                    justification=request.justification, texte_commercial=request.texte_commercial)


@router.get("/retention/proposals/{proposal_id}/decision")
def get_decision(proposal_id: str,
                 user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Derniere decision enregistree pour la proposition (reprise apres panne comprise)."""
    with read_app(settings) as db:
        proposal = scoped_proposal(db, proposal_id, user)
        row = db.one("""SELECT * FROM retention.proposal_decisions WHERE proposal_id=?
            ORDER BY proposal_version DESC, created_at DESC LIMIT 1""", (proposal_id,))
        if row is None:
            raise HTTPException(404, detail=NOT_FOUND)
        return decision_store._decision_payload(db, row, proposal, "found")


@router.post("/retention/proposals/{proposal_id}/ticket/recover")
def recover_ticket(proposal_id: str, request: RecoverRequest,
                   user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Reprise durable : reutilise l'accord enregistre apres une panne entre accord et ticket."""
    with read_app(settings) as db:
        scoped_proposal(db, proposal_id, user)
        ticket = call(decision_store.recover_ticket, db, proposal_id, owner=request.owner,
                      due_at=request.due_at, priority=request.priority, actor=user.subject)
        return {"ticket_id": ticket["ticket_id"], "proposal_id": proposal_id, "recovered": True}


@router.get("/retention/budget")
def budget(source: Literal["telco", "kkbox", "amex", "bank"],
           user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Plafond et engagements d'une source, dans l'unite de la source."""
    allowed_sources(user, source)
    with read_app(settings) as db:
        return decision_store.budget_state(db, source)


@router.put("/retention/budget/{source}")
def set_budget(source: Literal["telco", "kkbox", "amex", "bank"], request: BudgetCapRequest,
               user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Definit le plafond de la source (manager)."""
    allowed_sources(user, source)
    with read_app(settings) as db:
        return call(decision_store.set_budget_cap, db, source, request.cap_amount, user.subject)


@router.get("/crm/tickets")
def tickets(page: int = Query(1, ge=1, le=1_000_000), page_size: int = Query(25, ge=1, le=200),
            source: Literal["telco", "kkbox", "amex", "bank"] | None = None,
            owner: str | None = None, status: Literal["ouvert", "en_cours", "clos"] | None = None,
            late: bool | None = None,
            user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Liste CRM des tickets des sources autorisees, filtrable par responsable, statut et retard."""
    sources = allowed_sources(user, source)
    with read_app(settings) as db:
        return decision_store.list_tickets(db, sources, owner=owner, status=status, late=late,
                                           page=page, page_size=page_size)


@router.get("/crm/tickets/{ticket_id}")
def ticket(ticket_id: str, user: UserContext = Depends(require_manager),
           settings: Settings = Depends(get_settings)):
    """Detail CRM : responsable, echeance, priorite, statut, commentaires, retard, historique et resultats simules."""
    with read_app(settings) as db:
        return scoped_ticket(db, ticket_id, user)


@router.patch("/crm/tickets/{ticket_id}")
def update_ticket(ticket_id: str, request: TicketUpdate,
                  user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    with read_app(settings) as db:
        scoped_ticket(db, ticket_id, user)
        updated = decision_store.update_ticket(db, ticket_id, actor=user.subject, owner=request.owner,
                                               due_at=request.due_at, priority=request.priority,
                                               status=request.status, comment=request.comment)
        if updated is None:
            raise HTTPException(404, detail=NOT_FOUND)
        return updated


@router.post("/crm/tickets/{ticket_id}/results")
def contact_result(ticket_id: str, request: ContactResult,
                   user: UserContext = Depends(require_manager), settings: Settings = Depends(get_settings)):
    """Enregistre un resultat de contact simule : aucun contact client reel n'est effectue."""
    with read_app(settings) as db:
        scoped_ticket(db, ticket_id, user)
        result = decision_store.add_contact_result(db, ticket_id, outcome=request.outcome,
                                                   comment=request.comment, actor=user.subject)
        if result is None:
            raise HTTPException(404, detail=NOT_FOUND)
        return result
