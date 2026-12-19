import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

from app.core.permissions import RoleName
from app.core.security import MAX_PASSWORD_BYTES


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    email: str
    full_name: str
    role: RoleName = Field(validation_alias="role_name")
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None


class CurrentUser(UserOut):
    permissions: list[str]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]
    password: Annotated[str, StringConstraints(min_length=12, max_length=128)]
    role: RoleName

    @field_validator("password")
    @classmethod
    def _bcrypt_limit(cls, v: str) -> str:
        if len(v.encode()) > MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
        return v


class UserUpdate(BaseModel):
    role: RoleName | None = None
    is_active: bool | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: CurrentUser
