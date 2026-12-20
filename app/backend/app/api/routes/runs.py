"""Suivi des exécutions d'agents (commun T20/T21) : visible par son seul auteur, dans son périmètre."""

from fastapi import APIRouter, Depends

from app.agents.copilot.store import get_request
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
    """État d'un run : 404 si l'appelant n'en est pas l'auteur ou si son périmètre ne couvre pas ses sources.

    Un run Copilot renvoie aussi sa question et ``previous_run_id``.
    """
    with read_app(settings) as db:
        run = owned_run(db, run_id, user)
        request = get_request(db, run_id) if run["kind"] == "copilot" else None
    response = {key: run[key] for key in ("run_id", "kind", "source", "mode", "status", "error_code", "error_message",
                                          "limits", "executions", "created_at", "started_at", "finished_at", "result")}
    if request is not None:
        response.update(question=request["question"], previous_run_id=request["previous_run_id"])
    return response
