"""Suivi des exécutions d'agents (commun T20/T21) : visible par son seul auteur, dans son périmètre."""

from fastapi import APIRouter, Depends

from app.api.routes.retention import owned_run
from app.appdb import read_app
from app.core.config import Settings, get_settings
from app.core.security import ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER, UserContext, require_roles

router = APIRouter(prefix="/runs", tags=["runs"])


@router.get("/{run_id}")
def get_run(
    run_id: str,
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
    settings: Settings = Depends(get_settings),
):
    """État d'un run : 404 si l'appelant n'en est pas l'auteur ou si son périmètre ne couvre pas la source."""
    with read_app(settings) as db:
        run = owned_run(db, run_id, user)
    return {key: run[key] for key in ("run_id", "kind", "source", "mode", "status", "error_code", "error_message",
                                      "limits", "executions", "created_at", "started_at", "finished_at", "result")}
