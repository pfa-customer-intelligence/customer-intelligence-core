from fastapi import APIRouter, Depends

from app.core.security import ROLE_ADMIN, require_roles, UserContext
from app.schemas.common import MessageResponse

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/config", response_model=MessageResponse)
def get_admin_config(
    user: UserContext = Depends(require_roles(ROLE_ADMIN)),
) -> MessageResponse:
    return MessageResponse(
        message="Admin configuration endpoint is protected by backend role control.",
        context={"requested_by": user.subject},
    )
