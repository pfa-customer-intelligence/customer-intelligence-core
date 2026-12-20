from datetime import date

from fastapi import APIRouter, Depends, HTTPException

from app.api.routes.customers import Source
from app.core.config import Settings
from app.core.security import UserContext, require_roles, ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER
from app.dashboard_read import report
from app.gold import allowed_sources, get_gold_settings, read_gold

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("")
def dashboard(source: Source | None = None, start: date | None = None, end: date | None = None,
              user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
              settings: Settings = Depends(get_gold_settings)):
    sources = allowed_sources(user, source)
    if (start is None) != (end is None) or (start and end and (start > end or start.year < 1900 or end.year > 2200)):
        raise HTTPException(422, detail={"code": "invalid_period", "message": "Renseigner deux dates valides dans l'ordre (1900–2200)."})
    with read_gold(settings) as db:
        return report(db, sources, settings, (start, end) if start else None)
