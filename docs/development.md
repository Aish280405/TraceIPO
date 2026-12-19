# Development guide

## Environment

`scripts/bootstrap.sh` copies `.env.example` to `.env` and fills blank secrets. It never overwrites existing values.
`.env` is git-ignored. `.env.example` contains no secrets.

| Variable | Meaning |
| --- | --- |
| `ENVIRONMENT` | `development` or `production`. Tests use `test` |
| `SECRET_KEY` | JWT signing key, 32+ characters (required) |
| `POSTGRES_*` | Database credentials. The compose file builds `DATABASE_URL` from them |
| `CORS_ORIGINS` | JSON list of allowed browser origins |
| `STORAGE_BACKEND` | `local` or `s3` (then `S3_BUCKET`, `S3_REGION`, optional `S3_PREFIX`, `S3_ENDPOINT_URL`) |
| `ENABLE_DEMO_ACCOUNTS`, `DEMO_ACCOUNT_PASSWORD` | Development-only demo users and Tonbo case |

For S3, provide AWS credentials through the standard chain (environment variables, shared config, or a role). Do not put them in `.env.example`.

## Running

```bash
./scripts/bootstrap.sh
docker compose up --build        # add -d to detach
docker compose logs -f backend
docker compose down -v           # also deletes the database and storage volumes
```

Backend code and the frontend source are bind-mounted, so edits reload without a rebuild. After changing dependencies, run `docker compose up --build`.

## Tests

```bash
make test-backend     # pytest: builds traceipo_test from the real migrations, needs db and redis (started automatically)
make test-frontend    # vitest
make smoke            # needs the stack running
```

Backend tests cover health and readiness, auth (expiry, bad signature, deactivation), permissions by role, case create and
retrieve, storage (local and S3 via moto), settings validation, migration upgrade/downgrade and model drift, the append-only
audit trigger, and seed idempotency.

## Migrations

```bash
make migration m="describe change"   # autogenerate into backend/alembic/versions
make migrate
```

Always read the generated file. `test_upgrade_downgrade_roundtrip_and_no_model_drift` fails if models and migrations diverge.

## Production-style run

Set `ENVIRONMENT=production`, `ENABLE_DEMO_ACCOUNTS=false`, strong secrets, then:

```bash
docker compose --project-directory . -f docker-compose.yml -f infrastructure/docker-compose.prod.yml up --build -d
```

Create the first admin without demo accounts, for example from a shell in the backend container:

```bash
docker compose exec backend python - <<'PY'
from app.db.session import get_sessionmaker
from app.services.audit import AuditService
from app.services.users import UserService
with get_sessionmaker()() as db:
    UserService(db, AuditService(db)).create("you@example.com", "Your Name", input("password: "), "admin")
PY
```
