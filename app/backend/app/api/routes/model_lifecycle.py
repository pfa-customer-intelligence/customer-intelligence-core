"""T25 - Administration du cycle de vie des modèles versionnés MLflow."""

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings, get_settings
from app.core.security import ROLE_ADMIN, UserContext, require_roles
from models.lifecycle import LifecycleError, ModelRegistry

router = APIRouter(prefix="/admin/models", tags=["admin"])

MODEL_NAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{1,63}$"


class RegisterVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    artifact: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, min_length=1, max_length=5000)


class PromoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: int = Field(ge=1)
    expected_champion: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, min_length=1, max_length=500)


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    to_version: int | None = Field(default=None, ge=1)
    expected_champion: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, min_length=1, max_length=500)


def get_registry(settings: Settings = Depends(get_settings)) -> ModelRegistry:
    if not settings.mlflow_tracking_uri:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "mlflow_unavailable",
                "message": "Base MLflow non configurée (MLFLOW_TRACKING_URI).",
            },
        )
    return ModelRegistry(tracking_uri=settings.mlflow_tracking_uri)


def _http_error(exc: LifecycleError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


@router.get("")
def list_registered_models(
    _user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        return registry.list_models()
    except LifecycleError as exc:
        raise _http_error(exc) from exc


@router.get("/{model_name}")
def get_registered_model(
    model_name: str = Path(pattern=MODEL_NAME_PATTERN),
    _user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        return registry.get_model(model_name)
    except LifecycleError as exc:
        raise _http_error(exc) from exc


@router.post("/{model_name}/versions", status_code=201)
def register_model_version(
    payload: RegisterVersionRequest,
    response: Response,
    model_name: str = Path(pattern=MODEL_NAME_PATTERN),
    user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        result = registry.register_version(
            model_name,
            payload.run_id,
            actor=user.subject,
            artifact=payload.artifact,
            description=payload.description,
        )
    except LifecycleError as exc:
        raise _http_error(exc) from exc
    if not result["created"]:
        response.status_code = 200
    return result


@router.get("/{model_name}/compare")
def compare_model_versions(
    left: int = Query(ge=1),
    right: int = Query(ge=1),
    model_name: str = Path(pattern=MODEL_NAME_PATTERN),
    _user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        return registry.compare_versions(model_name, left, right)
    except LifecycleError as exc:
        raise _http_error(exc) from exc


@router.post("/{model_name}/promote")
def promote_model_version(
    payload: PromoteRequest,
    model_name: str = Path(pattern=MODEL_NAME_PATTERN),
    user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        return registry.promote(
            model_name,
            payload.version,
            actor=user.subject,
            expected_champion=payload.expected_champion,
            reason=payload.reason,
        )
    except LifecycleError as exc:
        raise _http_error(exc) from exc


@router.post("/{model_name}/rollback")
def rollback_model_version(
    payload: RollbackRequest,
    model_name: str = Path(pattern=MODEL_NAME_PATTERN),
    user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        return registry.rollback(
            model_name,
            actor=user.subject,
            to_version=payload.to_version,
            expected_champion=payload.expected_champion,
            reason=payload.reason,
        )
    except LifecycleError as exc:
        raise _http_error(exc) from exc


@router.get("/{model_name}/events")
def get_model_lifecycle_events(
    model_name: str = Path(pattern=MODEL_NAME_PATTERN),
    _user: UserContext = Depends(require_roles(ROLE_ADMIN)),
    registry: ModelRegistry = Depends(get_registry),
):
    try:
        return registry.events(model_name)
    except LifecycleError as exc:
        raise _http_error(exc) from exc
