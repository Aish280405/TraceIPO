"""Role-based access control. The API enforces these; the frontend only mirrors them."""

from enum import StrEnum


class RoleName(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    ADMIN = "admin"


class Permission(StrEnum):
    CASE_READ = "case:read"
    CASE_CREATE = "case:create"
    CASE_UPDATE = "case:update"
    REVIEW_DECIDE = "review:decide"
    USER_MANAGE = "user:manage"
    AUDIT_READ = "audit:read"
    POLICY_APPROVE = "policy:approve"
    DOCUMENT_READ = "document:read"
    DOCUMENT_UPLOAD = "document:upload"
    EXTRACTION_READ = "extraction:read"
    EXTRACTION_RUN = "extraction:run"
    INPUT_ENTER = "input:enter"


ROLE_PERMISSIONS: dict[RoleName, frozenset[Permission]] = {
    RoleName.ANALYST: frozenset(
        {
            Permission.CASE_READ,
            Permission.CASE_CREATE,
            Permission.CASE_UPDATE,
            Permission.DOCUMENT_READ,
            Permission.DOCUMENT_UPLOAD,
            Permission.EXTRACTION_READ,
            Permission.EXTRACTION_RUN,
            Permission.INPUT_ENTER,
        }
    ),
    RoleName.REVIEWER: frozenset(
        {
            Permission.CASE_READ,
            Permission.REVIEW_DECIDE,
            Permission.AUDIT_READ,
            Permission.POLICY_APPROVE,
            Permission.DOCUMENT_READ,
            Permission.EXTRACTION_READ,
        }
    ),
    RoleName.ADMIN: frozenset(Permission),
}


def role_has_permission(role: str, permission: Permission) -> bool:
    try:
        return permission in ROLE_PERMISSIONS[RoleName(role)]
    except ValueError:
        return False


def permissions_for(role: str) -> list[str]:
    try:
        return sorted(p.value for p in ROLE_PERMISSIONS[RoleName(role)])
    except ValueError:
        return []
