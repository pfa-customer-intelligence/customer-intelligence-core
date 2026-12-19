from fastapi import APIRouter, Depends

from app.core.security import UserContext, get_current_user
from app.schemas.common import UserInfo

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me", response_model=UserInfo)
def me(user: UserContext = Depends(get_current_user)) -> UserInfo:
    """Return the authenticated user's identity and granted roles/scopes.

    This endpoint is used by the frontend to adapt navigation. It is not an
    authorization control: every protected API route re-validates the token and
    enforces roles/scopes server-side.
    """
    return UserInfo(
        subject=user.subject,
        username=user.username,
        email=user.email,
        roles=sorted(user.roles),
        scopes=sorted(user.scopes),
    )
