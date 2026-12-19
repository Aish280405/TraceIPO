import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import AuditDep, CaseServiceDep, require_permission
from app.core.permissions import Permission
from app.models import User
from app.models.enums import CaseStatus
from app.schemas.audit import AuditEventOut
from app.schemas.cases import CaseCreate, CaseList, CaseOut, CaseUpdate

router = APIRouter(prefix="/cases", tags=["ipo-cases"])

Reader = Depends(require_permission(Permission.CASE_READ))


@router.post("", response_model=CaseOut, status_code=status.HTTP_201_CREATED, summary="Create an IPO case")
def create_case(
    data: CaseCreate,
    cases: CaseServiceDep,
    actor: User = Depends(require_permission(Permission.CASE_CREATE)),
):
    return cases.create(data, actor)


@router.get("", response_model=CaseList, summary="List IPO cases")
def list_cases(
    cases: CaseServiceDep,
    status_filter: Annotated[CaseStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=100, description="Match issuer name or reference")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    _: User = Reader,
):
    items, total = cases.list(status=status_filter, q=q, limit=limit, offset=offset)
    return CaseList(items=items, total=total, limit=limit, offset=offset)


@router.get("/{case_id}", response_model=CaseOut, summary="Get an IPO case")
def get_case(case_id: uuid.UUID, cases: CaseServiceDep, _: User = Reader):
    return cases.get(case_id)


@router.patch("/{case_id}", response_model=CaseOut, summary="Edit a draft IPO case")
def update_case(
    case_id: uuid.UUID,
    data: CaseUpdate,
    cases: CaseServiceDep,
    actor: User = Depends(require_permission(Permission.CASE_UPDATE)),
):
    return cases.update(case_id, data, actor)


@router.get(
    "/{case_id}/audit-events",
    response_model=list[AuditEventOut],
    summary="Audit trail for a case (reviewer, admin)",
)
def case_audit_events(
    case_id: uuid.UUID,
    cases: CaseServiceDep,
    audit: AuditDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    _: User = Depends(require_permission(Permission.AUDIT_READ)),
):
    cases.get(case_id)  # 404 if the case does not exist
    return audit.list_for_case(case_id, limit, offset)
