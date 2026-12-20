"""Copilot d'analyse (T20) : lancement d'un run borné ; suivi par ``GET /runs/{id}``.

Rôles ``analyst``, ``manager`` et ``admin`` (§13.1), avec au moins un périmètre ``source:<x>`` : les
sources autorisées sont figées au lancement. Un seul run Copilot à la fois par utilisateur. Pas de
reprise : relancer la question suffit.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.agents.copilot import KIND, store
from app.agents.copilot.runner import execute, limits
from app.api.routes.retention import NOT_FOUND, owned_run
from app.appdb import read_app
from app.core.config import Settings, get_settings
from app.core.security import ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER, UserContext, require_roles
from app.gold import allowed_sources

router = APIRouter(prefix="/copilot", tags=["copilot"])
BUSY = {"code": "copilot_run_in_progress", "message": "Une question est déjà en cours d'analyse : attendez sa fin."}


class CopilotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)
    previous_run_id: str | None = Field(default=None, max_length=64)


@router.post("/runs", status_code=202)
def start_run(
    request: CopilotRequest,
    background: BackgroundTasks,
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
    settings: Settings = Depends(get_settings),
):
    """Lance une analyse en arrière-plan et renvoie ``{run_id, status: queued}``.

    ``previous_run_id`` répond à une demande de précision : ce run doit appartenir à l'appelant, rester
    dans son périmètre et avoir l'issue ``clarification_needed``, sinon 404. Un second lancement pendant
    un run en cours répond 409 ``copilot_run_in_progress``.
    """
    sources = allowed_sources(user)
    question = request.question.strip()
    if not question or len(question) > settings.copilot_max_question_chars:
        raise HTTPException(422, detail={"code": "invalid_question", "message": "Question vide ou trop longue."})
    with read_app(settings) as db:
        if request.previous_run_id is not None:
            previous = owned_run(db, request.previous_run_id, user)
            if previous["kind"] != KIND or previous["status"] != "succeeded" or \
                    (previous["result"] or {}).get("outcome") != "clarification_needed":
                raise HTTPException(404, detail=NOT_FOUND)
        try:
            run_id = store.start_run(db, user_sub=user.subject, question=question, previous_run_id=request.previous_run_id,
                                     allowed_sources=sources, limits=limits(settings), max_seconds=settings.agent_max_seconds)
        except store.CopilotBusy:
            raise HTTPException(409, detail=BUSY) from None
    background.add_task(execute, settings, run_id)
    return {"run_id": run_id, "status": "queued"}
