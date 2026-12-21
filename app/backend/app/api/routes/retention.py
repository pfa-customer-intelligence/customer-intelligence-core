"""Retention Agent (T21) : lancement, reprise et consultation des propositions persistées.

Préparer ou reprendre exige explicitement le rôle ``analyst`` ou ``manager`` (§13.1) : le rôle
``admin`` seul ne suffit pas. Le périmètre ``source:<x>`` est contrôlé à chaque appel. Aucune route
ne décide, n'engage de budget ni ne crée de ticket (T22).
"""

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from app.agents.retention import SUPPORTED, store
from app.agents.retention.runner import execute, limits
from app.appdb import now, read_app
from app.core.config import Settings, get_settings
from app.core.security import (ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER, AuthError, UserContext, get_current_user,
                               require_roles)
from app.gold import SOURCES, allowed_sources

router = APIRouter(prefix="/retention", tags=["retention"])
PREPARERS = {ROLE_ANALYST, ROLE_MANAGER}
NOT_FOUND = {"code": "not_found", "message": "Ressource introuvable."}


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["telco", "kkbox", "amex", "bank"]


def require_preparer(user: UserContext = Depends(get_current_user)) -> UserContext:
    """Rôle métier explicite : ``has_any_role`` n'est pas utilisé, car il accepte ``admin`` seul."""
    if not user.roles & PREPARERS:
        raise AuthError(status.HTTP_403_FORBIDDEN, "Insufficient role for this operation.", "forbidden_role")
    return user


def supported_source(source: str) -> None:
    if source not in SUPPORTED:
        raise HTTPException(422, detail={"code": "source_not_supported",
                                         "message": "Source hors périmètre de rétention (telco et kkbox uniquement)."})


def owned_run(db, run_id: str, user: UserContext) -> dict:
    """Run de l'utilisateur, dans son périmètre ; sinon 404 sans indiquer s'il existe.

    Un run Copilot porte la liste de ses sources séparées par des virgules (vide avant cadrage ou pour
    un refus) : chacune doit être couverte par le périmètre actuel.
    """
    run = store.get_run(db, run_id)
    if run is None or run["user_sub"] != user.subject:
        raise HTTPException(404, detail=NOT_FOUND)
    sources = [source for source in run["source"].split(",") if source] if run["kind"] == "copilot" else [run["source"]]
    if not all("*" in user.scopes or f"source:{source}" in user.scopes for source in sources):
        raise HTTPException(404, detail=NOT_FOUND)
    return run


@router.post("/runs", status_code=202)
def start_run(
    request: RunRequest,
    background: BackgroundTasks,
    user: UserContext = Depends(require_preparer),
    settings: Settings = Depends(get_settings),
):
    """Lance une préparation en mode réel (lot publié de la source) en arrière-plan et renvoie ``run_id``."""
    supported_source(request.source)
    allowed_sources(user, request.source)
    with read_app(settings) as db:
        run_id = store.create_run(db, kind="retention", user_sub=user.subject, source=request.source, mode="real",
                                  limits=limits(settings))
    background.add_task(execute, settings, run_id)
    return {"run_id": run_id, "status": "queued"}


@router.post("/runs/{run_id}/resume", status_code=202)
def resume_run(
    run_id: str,
    background: BackgroundTasks,
    user: UserContext = Depends(require_preparer),
    settings: Settings = Depends(get_settings),
):
    """Reprend un run en échec, ou resté « running » au-delà de sa durée maximale (processus interrompu).

    Les mêmes propositions sont complétées, sans doublon.
    """
    with read_app(settings) as db:
        run = owned_run(db, run_id, user)
    if run["kind"] != "retention" or run["mode"] != "real":
        raise HTTPException(404, detail=NOT_FOUND)
    stale = run["status"] == "running" and run["started_at"] is not None and \
        run["started_at"] < now() - timedelta(seconds=settings.agent_max_seconds)
    if run["status"] != "failed" and not stale:
        raise HTTPException(409, detail={"code": "run_not_resumable", "message": "Seul un run en échec peut être repris."})
    background.add_task(execute, settings, run_id, resume=True)
    return {"run_id": run_id, "status": "queued"}


@router.get("/proposals")
def list_proposals(
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=200),
    source: Literal["telco", "kkbox", "amex", "bank"] | None = None,
    status_filter: Literal["preparee", "en_attente", "approuvee", "refusee", "a_reexaminer"] | None = Query(None, alias="status"),
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
    settings: Settings = Depends(get_settings),
):
    """Propositions des sources autorisées, filtrables par source et statut, paginées."""
    sources = allowed_sources(user, source)
    with read_app(settings) as db:
        return store.list_proposals(db, sources, status=status_filter, page=page, page_size=page_size)


@router.get("/proposals/{proposal_id}")
def get_proposal(
    proposal_id: str,
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
    settings: Settings = Depends(get_settings),
):
    """Détail : scores et versions, règles, offres écartées, hypothèses, texte et historique."""
    with read_app(settings) as db:
        proposal = store.get_proposal(db, proposal_id)
        if proposal is None or proposal["source"] not in SOURCES or not (
                "*" in user.scopes or f"source:{proposal['source']}" in user.scopes):
            raise HTTPException(404, detail=NOT_FOUND)
        proposal["events"] = store.events(db, proposal_id)
    proposal.pop("input_snapshot", None)
    proposal.pop("idempotency_key", None)
    return proposal
