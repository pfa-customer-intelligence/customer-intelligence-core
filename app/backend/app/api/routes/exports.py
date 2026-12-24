"""T24 - Exports filtres (clients, propositions, indicateurs), audit et idempotence."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app import exports as export_store
from app.appdb import read_app
from app.core.config import Settings, get_settings
from app.core.security import ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER, UserContext, require_roles

router = APIRouter(prefix="/exports", tags=["exports"])
READER = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN))
ADMIN = Depends(require_roles(ROLE_ADMIN))


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource: Literal["customers", "proposals", "indicators"]
    format: Literal["csv", "json"] = "csv"
    filters: dict[str, Any] = Field(default_factory=dict)


def call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except export_store.ExportError as exc:
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc


@router.post("")
def create_export(
    request: ExportRequest,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    user: UserContext = READER,
    settings: Settings = Depends(get_settings),
):
    """Cree un export fige, ou renvoie l'export existant pour une meme cle (200)."""
    result = call(export_store.create_export, settings, user=user, resource=request.resource,
                  fmt=request.format, filters=request.filters, idempotency_key=idempotency_key or "")
    response.status_code = 200 if result["replayed"] else 201
    response.headers["Location"] = result["download_url"]
    response.headers["Idempotent-Replayed"] = "true" if result["replayed"] else "false"
    return result


@router.get("")
def list_exports(
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=200),
    user: UserContext = READER,
    settings: Settings = Depends(get_settings),
):
    """Liste les exports de l'appelant (les autres restent invisibles)."""
    return export_store.list_exports(settings, user=user, page=page, page_size=page_size)


@router.get("/audit")
def audit(
    export_id: str | None = Query(None, max_length=64),
    event_type: Literal["export_created", "export_downloaded"] | None = None,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(25, ge=1, le=200),
    _user: UserContext = ADMIN,
    settings: Settings = Depends(get_settings),
):
    """Journal d'audit des actions sensibles liees aux exports (admin uniquement)."""
    return export_store.list_audit(settings, page=page, page_size=page_size,
                                   export_id=export_id, event_type=event_type)


@router.get("/{export_id}/download")
def download_export(
    export_id: str,
    user: UserContext = READER,
    settings: Settings = Depends(get_settings),
):
    """Telecharge le contenu fige de son propre export, si le perimetre actuel couvre encore ses sources."""
    row = call(export_store.export_for_download, settings, user=user, export_id=export_id)
    media_type = "text/csv; charset=utf-8" if row["format"] == "csv" else "application/json"
    filename = f"export-{row['resource']}-{row['export_id'][:8]}.{row['format']}"
    return Response(
        content=row["content"],
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
