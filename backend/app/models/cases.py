import uuid
from datetime import date

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, IdMixin, TimestampMixin, enum_type
from app.models.enums import CaseStatus, IssueType
from app.models.users import User


class IPOCase(IdMixin, TimestampMixin, Base):
    __tablename__ = "ipo_cases"

    reference: Mapped[str] = mapped_column(String(40), unique=True)
    issuer_name: Mapped[str] = mapped_column(String(300), index=True)
    issue_type: Mapped[IssueType] = mapped_column(enum_type(IssueType), default=IssueType.MAINBOARD)
    exchange: Mapped[str] = mapped_column(String(20), default="NSE")
    as_of_date: Mapped[date]
    as_of_locked: Mapped[bool] = mapped_column(default=False)
    issue_open_date: Mapped[date | None]
    issue_close_date: Mapped[date | None]
    status: Mapped[CaseStatus] = mapped_column(enum_type(CaseStatus), default=CaseStatus.DRAFT, index=True)
    current_version: Mapped[int] = mapped_column(default=1)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)

    created_by: Mapped[User] = relationship(lazy="joined")
    @property
    def created_by_name(self) -> str:
        return self.created_by.full_name

    documents: Mapped[list["Document"]] = relationship(back_populates="case")  # noqa: F821
    exceptions: Mapped[list["ExceptionRecord"]] = relationship(back_populates="case")  # noqa: F821
