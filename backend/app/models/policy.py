import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, TimestampMixin, enum_type
from app.models.enums import ComplianceStatus, PolicyStatus


class PolicyVersion(IdMixin, TimestampMixin, Base):
    __tablename__ = "policy_versions"
    __table_args__ = (UniqueConstraint("name", "version"),)

    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(50))
    status: Mapped[PolicyStatus] = mapped_column(enum_type(PolicyStatus), default=PolicyStatus.DRAFT)
    effective_from: Mapped[date | None]
    source_document_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_versions.id"))
    rules_yaml: Mapped[str] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]

    rules: Mapped[list["PolicyRule"]] = relationship(
        back_populates="policy_version", order_by="PolicyRule.ordinal"
    )


class PolicyRule(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "policy_rules"
    __table_args__ = (UniqueConstraint("policy_version_id", "rule_key"),)

    policy_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_versions.id"), index=True)
    rule_key: Mapped[str] = mapped_column(String(100))
    ordinal: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    clause_reference: Mapped[str | None] = mapped_column(String(200))
    rule_type: Mapped[str] = mapped_column(String(50))
    parameters: Mapped[JSONDict]
    is_mandatory: Mapped[bool] = mapped_column(default=True)

    policy_version: Mapped[PolicyVersion] = relationship(back_populates="rules")


class ComplianceResult(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "compliance_results"
    __table_args__ = (UniqueConstraint("case_id", "case_version", "policy_rule_id"),)

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    case_version: Mapped[int]
    policy_rule_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_rules.id"), index=True)
    status: Mapped[ComplianceStatus] = mapped_column(enum_type(ComplianceStatus))
    actual_value: Mapped[str | None] = mapped_column(String(200))
    threshold_value: Mapped[str | None] = mapped_column(String(200))
    details: Mapped[JSONDict | None]
    evaluated_at: Mapped[datetime]

    policy_rule: Mapped[PolicyRule] = relationship()
