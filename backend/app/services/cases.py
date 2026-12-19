import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.permissions import RoleName
from app.models import IPOCase, User
from app.models.enums import CaseStatus
from app.schemas.cases import CaseCreate, CaseUpdate
from app.services.audit import AuditService


def _snapshot(case: IPOCase) -> dict[str, Any]:
    return {
        "reference": case.reference,
        "issuer_name": case.issuer_name,
        "issue_type": case.issue_type.value,
        "exchange": case.exchange,
        "as_of_date": case.as_of_date.isoformat(),
        "issue_open_date": case.issue_open_date.isoformat() if case.issue_open_date else None,
        "issue_close_date": case.issue_close_date.isoformat() if case.issue_close_date else None,
        "status": case.status.value,
        "notes": case.notes,
    }


class CaseService:
    def __init__(self, db: Session, audit: AuditService):
        self.db = db
        self.audit = audit

    def create(self, data: CaseCreate, actor: User) -> IPOCase:
        case = IPOCase(
            reference=data.reference or f"IPO-{data.as_of_date.year}-{uuid.uuid4().hex[:8].upper()}",
            issuer_name=data.issuer_name,
            issue_type=data.issue_type,
            exchange=data.exchange,
            as_of_date=data.as_of_date,
            issue_open_date=data.issue_open_date,
            issue_close_date=data.issue_close_date,
            notes=data.notes,
            created_by_id=actor.id,
        )
        self.db.add(case)
        try:
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError("A case with this reference already exists") from exc
        self.db.refresh(case)
        self.audit.record(
            "case.created", "ipo_case", case.id, actor_id=actor.id, case_id=case.id, after=_snapshot(case)
        )
        self.db.commit()
        return case

    def get(self, case_id: uuid.UUID) -> IPOCase:
        case = self.db.get(IPOCase, case_id)
        if case is None:
            raise NotFoundError("IPO case not found")
        return case

    def list(
        self, *, status: CaseStatus | None, q: str | None, limit: int, offset: int
    ) -> tuple[list[IPOCase], int]:
        stmt = select(IPOCase)
        if status:
            stmt = stmt.where(IPOCase.status == status)
        if q:
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            stmt = stmt.where(
                IPOCase.issuer_name.ilike(f"%{escaped}%", escape="\\")
                | IPOCase.reference.ilike(f"%{escaped}%", escape="\\")
            )
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.db.scalars(stmt.order_by(IPOCase.created_at.desc(), IPOCase.id).limit(limit).offset(offset))
        return list(rows.unique()), total

    def update(self, case_id: uuid.UUID, data: CaseUpdate, actor: User) -> IPOCase:
        case = self.get(case_id)
        # Analysts may edit only their own cases; admins may edit any.
        if actor.role_name != RoleName.ADMIN and case.created_by_id != actor.id:
            raise ForbiddenError("Only the case creator or an admin can edit this case")
        if case.status != CaseStatus.DRAFT:
            raise ConflictError("Only draft cases can be edited")
        changes = data.model_dump(exclude_unset=True)
        if not changes:
            return case
        before = _snapshot(case)
        for field, value in changes.items():
            setattr(case, field, value)
        if case.issue_open_date and case.issue_close_date and case.issue_close_date < case.issue_open_date:
            self.db.rollback()
            raise ConflictError("issue_close_date cannot be before issue_open_date")
        self.audit.record(
            "case.updated",
            "ipo_case",
            case.id,
            actor_id=actor.id,
            case_id=case.id,
            before=before,
            after=_snapshot(case),
        )
        self.db.commit()
        self.db.refresh(case)
        return case
