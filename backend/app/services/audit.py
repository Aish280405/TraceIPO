import uuid
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent


class AuditService:
    """Writes append-only audit events in the caller's transaction."""

    def __init__(self, db: Session):
        self.db = db

    def record(
        self,
        action: str,
        entity_type: str,
        entity_id: uuid.UUID | str | None = None,
        *,
        actor_id: uuid.UUID | None = None,
        case_id: uuid.UUID | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str | None = None,
        ip_address: str | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else None,
            actor_id=actor_id,
            case_id=case_id,
            before_value=before,
            after_value=after,
            reason=reason,
            ip_address=ip_address,
            request_id=structlog.contextvars.get_contextvars().get("request_id"),
        )
        self.db.add(event)
        return event

    def list_for_case(self, case_id: uuid.UUID, limit: int = 100, offset: int = 0) -> list[AuditEvent]:
        stmt = (
            select(AuditEvent)
            .where(AuditEvent.case_id == case_id)
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id)
            .limit(limit)
            .offset(offset)
        )
        return list(self.db.scalars(stmt))
