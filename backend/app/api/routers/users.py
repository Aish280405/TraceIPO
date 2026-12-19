import uuid

from fastapi import APIRouter, Depends, status

from app.api.deps import UserServiceDep, require_permission
from app.core.permissions import Permission
from app.models import User
from app.schemas.users import UserCreate, UserOut, UserUpdate

router = APIRouter(prefix="/users", tags=["users"])

AdminOnly = Depends(require_permission(Permission.USER_MANAGE))


@router.get("", response_model=list[UserOut], summary="List users (admin)")
def list_users(users: UserServiceDep, _: User = AdminOnly) -> list[User]:
    return users.list()


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED, summary="Create a user (admin)")
def create_user(
    data: UserCreate, users: UserServiceDep, actor: User = Depends(require_permission(Permission.USER_MANAGE))
) -> User:
    return users.create(data.email, data.full_name, data.password, data.role.value, actor=actor)


@router.patch("/{user_id}", response_model=UserOut, summary="Change role or active state (admin)")
def update_user(
    user_id: uuid.UUID,
    data: UserUpdate,
    users: UserServiceDep,
    actor: User = Depends(require_permission(Permission.USER_MANAGE)),
) -> User:
    return users.update(user_id, actor, role=data.role.value if data.role else None, is_active=data.is_active)
