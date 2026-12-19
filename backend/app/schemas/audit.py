import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID | None
    actor_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: str | None
    before_value: dict[str, Any] | None
    after_value: dict[str, Any] | None
    reason: str | None
    request_id: str | None
    created_at: datetime
