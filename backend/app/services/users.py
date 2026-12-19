import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, UnauthorizedError
from app.core.security import DUMMY_HASH, hash_password, verify_password
from app.models import Role, User
from app.services.audit import AuditService


class UserService:
    def __init__(self, db: Session, audit: AuditService):
        self.db = db
        self.audit = audit

    def get(self, user_id: uuid.UUID) -> User | None:
        return self.db.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        return self.db.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))

    def list(self) -> list[User]:
        return list(self.db.scalars(select(User).order_by(User.created_at)))

    def _role(self, name: str) -> Role:
        role = self.db.scalar(select(Role).where(Role.name == name))
        if role is None:
            raise NotFoundError(f"Role '{name}' does not exist")
        return role

    def authenticate(self, email: str, password: str, ip: str | None = None) -> User:
        user = self.get_by_email(email)
        # Always run a bcrypt check so response time does not reveal whether the email exists.
        ok = verify_password(password, user.hashed_password if user else DUMMY_HASH)
        if user is None or not ok or not user.is_active:
            self.audit.record(
                "auth.login_failed",
                "user",
                user.id if user else None,
                actor_id=user.id if user else None,
                after={"email": email.strip().lower()},
                ip_address=ip,
            )
            self.db.commit()
            raise UnauthorizedError("Incorrect email or password")
        user.last_login_at = datetime.now(UTC)
        self.audit.record("auth.login", "user", user.id, actor_id=user.id, ip_address=ip)
        self.db.commit()
        return user

    def create(
        self, email: str, full_name: str, password: str, role: str, actor: User | None = None
    ) -> User:
        user = User(
            email=email.strip().lower(),
            full_name=full_name.strip(),
            hashed_password=hash_password(password),
            role=self._role(role),
        )
        self.db.add(user)
        try:
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError("A user with this email already exists") from exc
        self.audit.record(
            "user.created",
            "user",
            user.id,
            actor_id=actor.id if actor else None,
            after={"email": user.email, "role": role},
        )
        self.db.commit()
        return user

    def update(
        self, user_id: uuid.UUID, actor: User, role: str | None = None, is_active: bool | None = None
    ) -> User:
        user = self.get(user_id)
        if user is None:
            raise NotFoundError("User not found")
        before = {"role": user.role_name, "is_active": user.is_active}
        if user.id == actor.id and (is_active is False or (role and role != user.role_name)):
            raise ConflictError("You cannot change your own role or deactivate yourself")
        if role:
            user.role = self._role(role)
        if is_active is not None:
            user.is_active = is_active
        self.audit.record(
            "user.updated",
            "user",
            user.id,
            actor_id=actor.id,
            before=before,
            after={"role": user.role_name, "is_active": user.is_active},
        )
        self.db.commit()
        return user
