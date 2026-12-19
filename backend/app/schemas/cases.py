import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.enums import CaseStatus, IssueType

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=300)]


class CaseCreate(BaseModel):
    issuer_name: Name
    issue_type: IssueType = IssueType.MAINBOARD
    exchange: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=20)] = "NSE"
    as_of_date: date
    issue_open_date: date | None = None
    issue_close_date: date | None = None
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=40)] | None = None
    notes: Annotated[str, StringConstraints(max_length=5000)] | None = None

    @model_validator(mode="after")
    def _dates(self) -> "CaseCreate":
        if self.issue_open_date and self.issue_close_date and self.issue_close_date < self.issue_open_date:
            raise ValueError("issue_close_date cannot be before issue_open_date")
        return self


class CaseUpdate(BaseModel):
    issuer_name: Name | None = None
    issue_type: IssueType | None = None
    exchange: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=20)] | None = None
    as_of_date: date | None = None
    issue_open_date: date | None = None
    issue_close_date: date | None = None
    notes: Annotated[str, StringConstraints(max_length=5000)] | None = None


class CaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    reference: str
    issuer_name: str
    issue_type: IssueType
    exchange: str
    as_of_date: date
    as_of_locked: bool
    issue_open_date: date | None
    issue_close_date: date | None
    status: CaseStatus
    current_version: int
    notes: str | None
    created_by_id: uuid.UUID
    created_by_name: str = Field(validation_alias="created_by_name")
    created_at: datetime
    updated_at: datetime


class CaseList(BaseModel):
    items: list[CaseOut]
    total: int
    limit: int
    offset: int
