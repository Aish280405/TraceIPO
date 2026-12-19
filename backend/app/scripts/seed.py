"""Idempotent seed script.  Usage: python -m app.scripts.seed

Always: ensure the three roles exist and load policy YAML files from CONFIG_DIR/policies as
*draft* policy versions (a person must approve them).
Development only (ENVIRONMENT=development and ENABLE_DEMO_ACCOUNTS=true): demo users and the
Tonbo Imaging reference case. Demo accounts are never created in any other environment.
"""

import json
from datetime import date

import structlog
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.permissions import RoleName
from app.db.session import get_sessionmaker
from app.models import IPOCase, PolicyRule, PolicyVersion, Role
from app.models.enums import IssueType, PolicyStatus
from app.schemas.cases import CaseCreate
from app.services.audit import AuditService
from app.services.cases import CaseService
from app.services.users import UserService

log = structlog.get_logger("seed")

ROLE_DESCRIPTIONS = {
    RoleName.ANALYST: "Builds the IC note: uploads documents, reviews extracted values.",
    RoleName.REVIEWER: "Verifies figures, resolves exceptions, approves corrections.",
    RoleName.ADMIN: "Manages users and system configuration.",
}

DEMO_USERS = [
    ("analyst@demo.example.com", "Demo Analyst", RoleName.ANALYST),
    ("reviewer@demo.example.com", "Demo Reviewer", RoleName.REVIEWER),
    ("admin@demo.example.com", "Demo Admin", RoleName.ADMIN),
]


def seed_roles(db: Session) -> None:
    existing = {r.name for r in db.scalars(select(Role))}
    for name, description in ROLE_DESCRIPTIONS.items():
        if name.value not in existing:
            db.add(Role(name=name.value, description=description))
    db.commit()


def seed_policies(db: Session, settings: Settings) -> None:
    folder = settings.config_dir / "policies"
    if not folder.is_dir():
        log.warning("policy_dir_missing", path=str(folder))
        return
    for path in sorted(folder.glob("*.yaml")):
        raw = path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw)
        name, version = doc["name"], str(doc["version"])
        if db.scalar(select(PolicyVersion).where(PolicyVersion.name == name, PolicyVersion.version == version)):
            continue
        policy = PolicyVersion(name=name, version=version, status=PolicyStatus.DRAFT, rules_yaml=raw)
        for i, rule in enumerate(doc["rules"], start=1):
            policy.rules.append(
                PolicyRule(
                    rule_key=rule["key"],
                    ordinal=i,
                    title=rule["title"],
                    clause_reference=rule.get("clause_reference"),
                    rule_type=rule["type"],
                    parameters=rule.get("parameters", {}),
                    is_mandatory=rule.get("mandatory", True),
                )
            )
        db.add(policy)
        log.info("policy_seeded", name=name, version=version, rules=len(policy.rules))
    db.commit()


def seed_demo(db: Session, settings: Settings) -> None:
    password = settings.demo_account_password.get_secret_value()
    audit = AuditService(db)
    users = UserService(db, audit)
    for email, full_name, role in DEMO_USERS:
        if users.get_by_email(email) is None:
            users.create(email, full_name, password, role.value)
            log.info("demo_user_created", email=email, role=role.value)
    fixture = settings.data_dir / "fixtures" / "tonbo_reference_case.json"
    if not fixture.is_file():
        return
    data = json.loads(fixture.read_text(encoding="utf-8"))
    if db.scalar(select(IPOCase).where(IPOCase.reference == data["reference"])):
        return
    analyst = users.get_by_email("analyst@demo.example.com")
    assert analyst is not None
    CaseService(db, audit).create(
        CaseCreate(
            reference=data["reference"],
            issuer_name=data["issuer_name"],
            issue_type=IssueType(data["issue_type"]),
            exchange=data["exchange"],
            as_of_date=date.fromisoformat(data["as_of_date"]),
            issue_open_date=date.fromisoformat(data["issue_open_date"]),
            issue_close_date=date.fromisoformat(data["issue_close_date"]),
            notes=data["notes"],
        ),
        analyst,
    )
    log.info("demo_case_created", reference=data["reference"])


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    with get_sessionmaker()() as db:
        seed_roles(db)
        seed_policies(db, settings)
        if settings.demo_accounts_active:
            seed_demo(db, settings)
        else:
            log.info("demo_accounts_skipped", environment=settings.environment)


if __name__ == "__main__":
    main()
