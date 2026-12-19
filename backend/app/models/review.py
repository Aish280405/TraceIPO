import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, TimestampMixin, enum_type
from app.models.cases import IPOCase
from app.models.enums import DecisionType, ExceptionStatus, ExceptionType


class ExceptionRecord(IdMixin, TimestampMixin, Base):
    __tablename__ = "exceptions"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    exception_type: Mapped[ExceptionType] = mapped_column(enum_type(ExceptionType))
    status: Mapped[ExceptionStatus] = mapped_column(
        enum_type(ExceptionStatus), default=ExceptionStatus.OPEN, index=True
    )
    rank: Mapped[int] = mapped_column(Integer, default=0)  # ordered by effect on the decision
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    field_key: Mapped[str | None] = mapped_column(String(100))
    blocks: Mapped[JSONDict | None]  # what this exception blocks or affects
    resolved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None]
    resolution_reason: Mapped[str | None] = mapped_column(Text)

    case: Mapped[IPOCase] = relationship(back_populates="exceptions")


class ReviewDecision(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "review_decisions"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    decision_type: Mapped[DecisionType] = mapped_column(enum_type(DecisionType))
    exception_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("exceptions.id"), index=True)
    verified_field_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("verified_field_versions.id"))
    reason: Mapped[str] = mapped_column(Text)  # required: every change needs a reason
    before_value: Mapped[JSONDict | None]
    after_value: Mapped[JSONDict | None]
    decided_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)

    exception: Mapped[ExceptionRecord | None] = relationship()
