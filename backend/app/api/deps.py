"""FastAPI dependency wiring (database, settings, storage, services, authorization)."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.permissions import Permission, role_has_permission
from app.core.security import decode_access_token
from app.db.session import session_scope
from app.documents.dispatch import CeleryDispatcher, JobDispatcher
from app.documents.service import DocumentService
from app.extraction.service import ExtractionService
from app.models import User
from app.services.audit import AuditService
from app.services.cases import CaseService
from app.services.users import UserService
from app.storage import get_storage
from app.storage.base import StorageBackend

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

SettingsDep = Annotated[Settings, Depends(get_settings)]
DbSession = Annotated[Session, Depends(session_scope)]
StorageDep = Annotated[StorageBackend, Depends(get_storage)]


def get_audit_service(db: DbSession) -> AuditService:
    return AuditService(db)


AuditDep = Annotated[AuditService, Depends(get_audit_service)]


def get_user_service(db: DbSession, audit: AuditDep) -> UserService:
    return UserService(db, audit)


def get_case_service(db: DbSession, audit: AuditDep) -> CaseService:
    return CaseService(db, audit)


UserServiceDep = Annotated[UserService, Depends(get_user_service)]
CaseServiceDep = Annotated[CaseService, Depends(get_case_service)]


def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme)], settings: SettingsDep, users: UserServiceDep
) -> User:
    """Authenticate the bearer token. The user and role are re-read from the database on every
    request, so deactivation and role changes take effect immediately."""
    if not token:
        raise UnauthorizedError("Not authenticated")
    user = users.get(decode_access_token(settings, token))
    if user is None or not user.is_active:
        raise UnauthorizedError("Invalid or expired token")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_permission(permission: Permission) -> Callable[..., User]:
    def checker(user: CurrentUser) -> User:
        if not role_has_permission(user.role_name, permission):
            raise ForbiddenError(f"Your role ({user.role_name}) lacks the '{permission.value}' permission")
        return user

    return checker


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def get_dispatcher() -> JobDispatcher:
    return CeleryDispatcher()


def get_document_service(
    db: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
    audit: AuditDep,
    dispatcher: Annotated[JobDispatcher, Depends(get_dispatcher)],
) -> DocumentService:
    return DocumentService(db, storage, settings, audit, dispatcher)


DocumentServiceDep = Annotated[DocumentService, Depends(get_document_service)]


def get_extraction_service(
    db: DbSession, settings: SettingsDep, audit: AuditDep, dispatcher: Annotated[JobDispatcher, Depends(get_dispatcher)]
) -> ExtractionService:
    return ExtractionService(db, settings, audit, dispatcher)


ExtractionServiceDep = Annotated[ExtractionService, Depends(get_extraction_service)]
