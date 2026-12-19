from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import CurrentUser, SettingsDep, UserServiceDep, client_ip
from app.core.permissions import permissions_for
from app.core.security import create_access_token
from app.models import User
from app.schemas.users import CurrentUser as CurrentUserOut
from app.schemas.users import TokenOut

router = APIRouter(prefix="/auth", tags=["auth"])


def _current(user: User) -> CurrentUserOut:
    base = CurrentUserOut.model_validate({**_attrs(user), "permissions": permissions_for(user.role_name)})
    return base


def _attrs(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role_name": user.role_name,
        "is_active": user.is_active,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
    }


@router.post("/login", response_model=TokenOut, summary="Log in with email and password")
def login(
    request: Request,
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    users: UserServiceDep,
    settings: SettingsDep,
) -> TokenOut:
    """OAuth2 password flow. Send `username` (the email) and `password` as form fields."""
    user = users.authenticate(form.username, form.password, ip=client_ip(request))
    token, expires_in = create_access_token(settings, user.id)
    return TokenOut(access_token=token, expires_in=expires_in, user=_current(user))


@router.get("/me", response_model=CurrentUserOut, summary="Current user and permissions")
def me(user: CurrentUser) -> CurrentUserOut:
    return _current(user)


@router.post("/refresh", response_model=TokenOut, summary="Exchange a valid token for a fresh one")
def refresh(user: CurrentUser, settings: SettingsDep) -> TokenOut:
    token, expires_in = create_access_token(settings, user.id)
    return TokenOut(access_token=token, expires_in=expires_in, user=_current(user))
