"""Customer consultation routes (T17 shell).

These routes demonstrate backend-enforced auth/role/scope controls.
Real data access will be plugged in by T18+ using authorized Gold views.
"""

from fastapi import APIRouter, Depends, Query

from app.core.security import UserContext, require_roles, require_scope, ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER
from app.schemas.common import MessageResponse

router = APIRouter(prefix="/customers", tags=["customers"])


@router.get("", response_model=MessageResponse)
def list_customers(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    source: str | None = Query(None, description="Data source filter (telco/kkbox/amex/bank)."),
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
) -> MessageResponse:
    # Scope is enforced per requested source when provided.
    if source is not None:
        require_scope(f"source:{source}")(user)
    return MessageResponse(
        message="Customer listing endpoint is ready. Data wiring is delivered by T18.",
        context={
            "page": page,
            "page_size": page_size,
            "source": source,
            "requested_by": user.subject,
        },
    )


@router.get("/{customer_id}", response_model=MessageResponse)
def get_customer(
    customer_id: str,
    user: UserContext = Depends(require_roles(ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN)),
) -> MessageResponse:
    # Convention: customer_id starts with source prefix (e.g. telco:...).
    source = customer_id.split(":", 1)[0] if ":" in customer_id else None
    if source:
        require_scope(f"source:{source}")(user)
    return MessageResponse(
        message="Customer detail endpoint is ready. Data wiring is delivered by T18.",
        context={"customer_id": customer_id, "requested_by": user.subject},
    )
