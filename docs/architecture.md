# TraceIPO architecture (Phase 1)

## Operating principle

| Actor | Does | Guardrail |
| --- | --- | --- |
| AI (LLM API, schema-checked) | Finds values and their pages; drafts narrative labelled as AI text | Never does arithmetic or gives a policy verdict |
| Code (Python `Decimal`, YAML rules) | Converts units, calculates on unrounded values, runs policy checks, scores confidence from checks | Never counts an uncertain input as a pass |
| People (analyst, reviewer, committee) | Resolve conflicts, approve corrections, decide | Every change needs a reason and is logged |

Policy and exposure files are confidential and are parsed on our servers. Only public offer-document text may go to the
LLM API. `documents.confidentiality` records this per document so the extraction phase can enforce it.

## System view

```mermaid
flowchart LR
  Browser --> FE[frontend: Vite dev server / nginx]
  FE -- /api proxy --> API[backend: FastAPI]
  API --> PG[(PostgreSQL)]
  API --> Redis[(Redis)]
  API --> Store[[Storage: local FS or S3]]
  Redis --> Worker[Celery worker]
  Worker --> PG
  Worker --> Store
  Init[init: alembic upgrade + seed] --> PG
```

Docker Compose services: `db`, `redis`, `init` (one-shot migrations and seed), `backend`, `worker`, `frontend`.
`backend` and `worker` start only after `init` exits successfully, so every service sees a migrated schema.

## Backend (`backend/app`)

| Package | Role |
| --- | --- |
| `core/` | `config` (pydantic-settings, validated at startup), `logging` (structlog, JSON or console), `errors` (domain errors and handlers), `security` (bcrypt, JWT), `permissions` (RBAC table), `middleware` (request id, access log) |
| `models/` | SQLAlchemy 2.0 models, one module per area |
| `schemas/` | Pydantic request and response models |
| `services/` | Business logic (`CaseService`, `UserService`, `AuditService`). Routers stay thin |
| `api/deps.py` | Dependency injection: DB session, settings, storage, services, current user, `require_permission` |
| `api/routers/` | `auth`, `users`, `cases` under `/api/v1`; `health` at `/health` |
| `storage/` | `StorageBackend` interface with `LocalStorage` and `S3Storage` |
| `worker/` | Celery app and tasks (`system.ping` only in Phase 1) |
| `scripts/seed.py` | Idempotent roles, draft policy, and (development only) demo data |

Conventions:

* Sync SQLAlchemy with psycopg 3. Services commit explicitly, so one request is one transaction.
* Every error response is `{"error": {"code", "message", "request_id", "details"}}`. The `X-Request-ID` header is echoed and appears in every log line.
* Settings fail fast: missing or short `SECRET_KEY`, demo accounts in production, or S3 without a bucket stop the app at startup.
* Migrations read `DATABASE_URL` directly so they run without app secrets.

### Authentication and authorization

* `POST /api/v1/auth/login` (OAuth2 password form, so the Swagger "Authorize" button works) returns a signed JWT (HS256, 60 min by default).
* The token carries only the user id. The user, role and active flag are **re-read from the database on every request**, so deactivation and role changes apply immediately to existing tokens.
* Login failures cost the same bcrypt work for unknown and known emails and return the same message. Success and failure are written to the audit log.
* Permissions are checked in the API with `require_permission(...)`. The frontend only hides controls.

| Permission | analyst | reviewer | admin |
| --- | :-: | :-: | :-: |
| `case:read` | yes | yes | yes |
| `case:create`, `case:update` | yes | no | yes |
| `review:decide` | no | yes | yes |
| `audit:read` | no | yes | yes |
| `policy:approve` | no | yes | yes |
| `user:manage` | no | no | yes |

Analysts may edit only their own draft cases; admins may edit any draft case.

### API surface (Phase 1)

`POST /auth/login`, `GET /auth/me`, `POST /auth/refresh`; `GET|POST /users`, `PATCH /users/{id}`;
`POST|GET /cases`, `GET|PATCH /cases/{id}`, `GET /cases/{id}/audit-events`; `GET /health/live`, `GET /health/ready`.
Full schemas are in Swagger at `/docs`.

## Data model

All primary keys are UUIDs (`gen_random_uuid()` server default). All timestamps are `timestamptz`. Enums are stored as
`VARCHAR` with `CHECK` constraints. Foreign keys do not cascade deletes, so evidence is never removed implicitly.

```mermaid
erDiagram
  roles ||--o{ users : has
  users ||--o{ ipo_cases : creates
  ipo_cases ||--o{ documents : has
  documents ||--o{ document_versions : versions
  document_versions ||--o{ document_pages : pages
  ipo_cases ||--o{ extracted_field_candidates : proposes
  document_pages ||--o{ extracted_field_candidates : cites
  extracted_field_candidates ||--o{ verified_field_versions : accepted_as
  ipo_cases ||--o{ verified_field_versions : holds
  ipo_cases ||--o{ calculated_metrics : derives
  policy_versions ||--o{ policy_rules : contains
  policy_rules ||--o{ compliance_results : evaluated_in
  ipo_cases ||--o{ compliance_results : has
  ipo_cases ||--o{ exceptions : raises
  exceptions ||--o{ review_decisions : resolved_by
  ipo_cases ||--o{ review_decisions : records
  ipo_cases ||--o{ audit_events : logs
  ipo_cases ||--o{ generated_artifacts : produces
  ipo_cases ||--o{ processing_jobs : runs
```

| Table | Notes |
| --- | --- |
| `roles`, `users` | Roles seeded by the migration. Email unique, bcrypt hash |
| `ipo_cases` | Issuer, issue type, as-of date and lock flag, status, case `current_version`, creator |
| `documents`, `document_versions`, `document_pages` | One logical document, many uploaded versions (sha256, storage key, OCR status). Pages hold text, OCR confidence and layout boxes for source highlighting |
| `extracted_field_candidates` | What an extractor proposed: raw text, numeric value, unit, period, source text and box, check results. Never used in calculations directly |
| `verified_field_versions` | Immutable, versioned accepted values with source page, reason and verifier. A correction adds a version and links `supersedes_id`; the original is kept |
| `calculated_metrics` | Decimal outputs tied to a case version, with formula and input references |
| `policy_versions`, `policy_rules` | Versioned rules with clause references. Status `draft` until a person approves |
| `compliance_results` | Per case version and rule: pass, fail, conditional, manual review, binding, monitor |
| `exceptions`, `review_decisions` | Ranked inbox items and the decisions that resolve them. `review_decisions.reason` is `NOT NULL` |
| `audit_events` | **Append-only**: a database trigger rejects `UPDATE` and `DELETE` |
| `generated_artifacts`, `processing_jobs` | Output files per case version, and Celery job tracking |

Money and ratio columns use `NUMERIC(30,8)`. No floats hold currency values.

## Storage

`StorageBackend` (`put`, `get`, `exists`, `delete`, `check`) hides where bytes live. `STORAGE_BACKEND=local` writes under
`LOCAL_STORAGE_PATH` (a Docker volume) with atomic replace. `STORAGE_BACKEND=s3` uses boto3 with the standard AWS credential
chain, an optional key prefix, an optional endpoint (S3-compatible stores), and server-side encryption (AES256).
Keys are validated (no absolute paths, `..`, empty segments or backslashes). Readiness reports storage health.

## Frontend (`frontend/src`)

React 18, TypeScript, Vite, Tailwind v4, shadcn/ui-style components (`components.json` is set up for `npx shadcn add`),
React Router v6, TanStack Query.

* `lib/api.ts`: typed fetch client, error envelope mapped to `ApiError` (with field errors), automatic logout on a 401 for authenticated calls.
* `lib/auth.tsx`: `AuthProvider`, `useAuth()` with `can(permission)` and `hasRole(...)`. Token lives in `sessionStorage`.
* `components/ProtectedRoute.tsx`: redirects anonymous users, shows "Access denied" for the wrong role or permission.
* `components/ErrorBoundary.tsx`: root and per-page boundaries.
* `components/layout/`: `AppLayout`, `PageHeader`.
* Pages: login, case list (search, pagination), new case, case detail (with audit trail for reviewer and admin), users (admin).

## Known limits and deliberate omissions

* No login rate limiting or account lockout yet. Put a rate limit at the proxy before exposing the API.
* Tokens are not revocable before expiry, apart from deactivating the user. `sessionStorage` is exposed to any XSS; a hardened deployment should move to httpOnly cookies with CSRF protection.
* No TLS in this repo. Terminate TLS in front of the stack.
* Document upload, OCR, extraction, validation, calculation, policy evaluation, review workflow and file generation are not implemented. The schema is ready for them.
* Extraction accuracy and time saved are not measured. Nothing in this repo claims otherwise.
* Policy thresholds in `config/policies/` are transcribed from the deck, have no clause references, and must be checked against the scanned policy and approved before use.
* Only the development stack was run end to end. The production override builds and validates but was not started.

## Roadmap

1. **Phase 1 (this repo):** foundation.
2. Vault: upload, checksum, PyMuPDF/pdfplumber text, Tesseract OCR, as-of date lock.
3. Extract and validate: schema-checked LLM extraction of public text, source hierarchy, unit, period and total checks.
4. Calculate and check: Decimal calculations, policy YAML approval, seven mandatory checks, maximum application.
5. Review: exception inbox, change-impact preview, versioned corrections.
6. Generate: IPO working `.xlsx`, IC note `.docx`, exception report `.xlsx`, audit log `.csv`.
