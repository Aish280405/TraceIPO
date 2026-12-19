# TraceIPO

Decision support for IPO appraisal. Every number links to its source page, and a person approves every output.
**AI finds and drafts. Code calculates. People decide.** The system never makes or executes an investment decision.

Reference case: Tonbo Imaging India Limited IPO, October 2026.

This repository is at **Phase 3: evidence-backed extraction**, on top of the Phase 2 document vault and the Phase 1 foundation (auth, roles, schema, IPO cases, infrastructure).
Upload PDFs, spreadsheets, Word files, CSVs and images to a case; they are validated, stored immutably, parsed page by page (text, tables, OCR) by a Celery worker, and served through a viewer API with citation coordinates. Policy and exposure files are restricted and can never reach an AI provider.
Phase 3 adds schema-driven extraction of issuer, issue, financial and anchor fields from public documents through an interchangeable LLM provider (AWS Bedrock, plus a labelled mock for tests). Every result carries its page, quote, box, checks and model, unsupported claims are flagged, and missing fields stay missing. Policy and exposure inputs use deterministic parsing and reviewed forms, never a model. **The Bedrock path has not yet been run against a live AWS account** (see the architecture notes). Validation across sources, calculation, review and output generation arrive in later phases; their tables already exist.

## Quick start

Requirements: Docker Desktop (Compose v2.24+), `openssl`, `bash`.

```bash
git clone <repo-url> && cd TraceIPO
./scripts/bootstrap.sh          # creates .env and generates SECRET_KEY, POSTGRES_PASSWORD, DEMO_ACCOUNT_PASSWORD
docker compose up --build       # first build takes a few minutes
```

| What | URL |
| --- | --- |
| Web app | http://localhost:5173 |
| Swagger UI | http://localhost:8000/docs |
| ReDoc / OpenAPI | http://localhost:8000/redoc, http://localhost:8000/openapi.json |
| Liveness / readiness | http://localhost:8000/health/live, http://localhost:8000/health/ready |

Sign in with `analyst@demo.example.com`, `reviewer@demo.example.com` or `admin@demo.example.com`. The shared password is
`DEMO_ACCOUNT_PASSWORD` in your `.env`. Demo accounts and the Tonbo demo case exist **only** when
`ENVIRONMENT=development` and `ENABLE_DEMO_ACCOUNTS=true`; the backend refuses to start with them enabled in production.

Ports are bound to `127.0.0.1`. Change `FRONTEND_PORT`, `BACKEND_PORT` or `POSTGRES_HOST_PORT` in `.env` if they clash.

## Common tasks

```bash
make test           # backend (pytest) and frontend (vitest) inside containers
make smoke          # end-to-end checks against the running stack
make lint           # ruff + tsc
make migration m="add thing"   # autogenerate an Alembic revision
make migrate | make seed
```

## Repository layout

| Path | Purpose |
| --- | --- |
| `backend/` | FastAPI app (`app/`), Alembic migrations (`alembic/`), Dockerfile |
| `frontend/` | React, TypeScript, Vite, Tailwind v4, shadcn/ui-style components |
| `infrastructure/` | Production compose override and deployment notes |
| `config/` | Draft policy rules (a person approves) and `extraction/` (field registry, price table) |
| `templates/` | Word and Excel templates for generated outputs (later phases) |
| `tests/backend`, `tests/smoke` | Backend test suite (with synthetic document fixtures) and stack smoke test. Frontend tests sit beside the code |
| `scripts/` | `bootstrap.sh` |
| `data/fixtures/` | Seed fixtures (Tonbo reference case metadata) |
| `docs/` | [Architecture](docs/architecture.md), [development guide](docs/development.md) |
