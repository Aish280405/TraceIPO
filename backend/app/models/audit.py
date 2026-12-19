import uuid

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict


class AuditEvent(IdMixin, CreatedAtMixin, Base):
    """Append-only. A database trigger rejects UPDATE and DELETE (see migration 0001)."""

    __tablename__ = "audit_events"

    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(100), index=True)
    entity_type: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[str | None] = mapped_column(String(64))
    before_value: Mapped[JSONDict | None]
    after_value: Mapped[JSONDict | None]
    reason: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(String(64))
