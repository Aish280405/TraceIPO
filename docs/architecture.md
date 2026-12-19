# TraceIPO architecture (Phases 1 and 2)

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
| `documents/` | Upload validation, `DocumentService`, parsers (`parsers/`), pipeline, citation lookup, job dispatch |
| `ai/` | Confidentiality rules and the AI gateway (the only route to an LLM provider) |
| `worker/` | Celery app and tasks (`system.ping`, `documents.process_version`) |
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
| `document:read` | yes | yes | yes |
| `document:upload` | yes | no | yes |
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
| `documents`, `document_versions`, `document_pages`, `document_tables` | One logical document, many immutable uploaded versions. Pages hold text, OCR confidence, word and line boxes and a page image key. Tables keep rows, columns and boxes. See Phase 2 above |
| `extracted_field_candidates` | What an extractor proposed: raw text, numeric value, unit, period, source text and box, check results. Never used in calculations directly |
| `verified_field_versions` | Immutable, versioned accepted values with source page, reason and verifier. A correction adds a version and links `supersedes_id`; the original is kept |
| `calculated_metrics` | Decimal outputs tied to a case version, with formula and input references |
| `policy_versions`, `policy_rules` | Versioned rules with clause references. Status `draft` until a person approves |
| `compliance_results` | Per case version and rule: pass, fail, conditional, manual review, binding, monitor |
| `exceptions`, `review_decisions` | Ranked inbox items and the decisions that resolve them. `review_decisions.reason` is `NOT NULL` |
| `audit_events` | **Append-only**: a database trigger rejects `UPDATE` and `DELETE` |
| `generated_artifacts`, `processing_jobs` | Output files per case version, and Celery job tracking |

Money and ratio columns use `NUMERIC(30,8)`. No floats hold currency values.

## Document vault and parsing (Phase 2)

### Ingestion

`POST /api/v1/cases/{case_id}/documents` (multipart) validates, stores, records and queues a document.
`POST /api/v1/documents/{id}/versions` adds a new version of an existing one.

| Captured per upload | Where |
| --- | --- |
| Document ID, IPO case ID, document type, source owner, title, confidentiality | `documents` |
| Version number, original filename, SHA-256, size, detected type, declared content type | `document_versions` |
| Publication date (printed on the file), retrieval timestamp (supplied, default now), ingestion timestamp (server) | `document_versions` |
| Processing status, pages done, heartbeat, parse error and warnings | `document_versions` |

Supported types per document type (the file's bytes decide the type, never the client's `Content-Type`):

| Document type | PDF | XLSX | DOCX | CSV | PNG/JPEG | Default class |
| --- | :-: | :-: | :-: | :-: | :-: | --- |
| `rhp` | yes | | | | | public |
| `anchor_letter` | yes | yes | | yes | | public (assumption, see below) |
| `price_band_ad` | yes | | | | yes | public |
| `exchange_snapshot` (NSE/BSE) | yes | yes | | yes | yes | public |
| `rating_rationale` | yes | | | | | public |
| `policy` | yes | | yes | | yes | **restricted** |
| `exposure_summary` | yes | yes | | yes | | **restricted** |
| `ipo_working_template` | | yes | | | | **restricted** |
| `ic_note_template` | | | yes | | | **restricted** |

Validation (`documents/validation.py`):

* Size limit (`MAX_UPLOAD_BYTES`, default 300 MiB), checked from `Content-Length` before the body is read and again while hashing the stream.
* Signature check: `%PDF-`, PNG and JPEG magic numbers, ZIP structure for XLSX/DOCX, binary-magic and NUL rejection for CSV. The extension must agree with the content, and the type must be allowed for the document type. Macro-enabled and legacy formats (`.xlsm`, `.doc`, ...) are refused.
* Archives are never extracted to disk. Metadata is inspected for entry count, total expanded size, per-entry compression ratio (zip bombs), encryption, traversal names (`..`, absolute, backslash), macros (`vbaProject.bin`), executables and nested archives. XLSX/DOCX are then read in memory (`defusedxml` for XML).
* Filenames are reduced to a safe basename for display. **Storage keys are built only from server-generated UUIDs** (`cases/{case}/documents/{doc}/v{n}/original.{ext}`), so no client text reaches a path.
* Originals are written with `overwrite=False` (atomic hard-link on local disk, existence check on S3) and are never modified. A trigger on `document_versions` rejects changes to identity columns (sha256, key, size, filename, version, case, timestamps) and all deletes. Only processing state may change.
* Duplicates: `UNIQUE (case_id, sha256)`. The same bytes in the same case return `409 duplicate_document` naming the existing version, whatever the filename or type. The same file may be used in a different case.
* Documents published after the case's as-of date are flagged `after_as_of_date` and hidden from the default listing.

### Parsing pipeline (`documents/pipeline.py`, Celery task `documents.process_version`)

```mermaid
flowchart LR
  Upload --> Validate --> Store[(Storage: original)] --> Job[processing_jobs row] --> Q[Celery]
  Q --> Claim[claim version] --> Page[parse page N] --> Save[page row + tables + image] --> Batch{every 10 pages}
  Batch -- commit, heartbeat, progress --> Page
  Page --> Done[parsed / failed]
```

| Stage | Tool | Stored |
| --- | --- | --- |
| Page text, words, line boxes | PyMuPDF | `document_pages.text`, `layout` (words `[x0,y0,x1,y1,text,line_id]`, lines) |
| Financial tables | pdfplumber (ruled lines first; text strategy only on numeric-dense pages without lines) | `document_tables`: rows, columns, table box, per-cell boxes |
| Scanned pages (fewer than `OCR_MIN_TEXT_CHARS` characters in the text layer) | Tesseract at 300 dpi after grayscale, autocontrast, median denoise, Otsu binarisation | text, word boxes converted to PDF points, mean confidence (0..1), the preprocessing steps |
| PNG/JPEG | Tesseract | same as scanned pages |
| XLSX, CSV, DOCX | openpyxl, csv, python-docx | one page per sheet / 500 rows / 40 blocks, tables cell by cell |
| Page image | PyMuPDF render, JPEG | `document_pages.image_key` in storage |

Every page keeps: original PDF page index (0-based) and page number (1-based), printed page label where detected (a lone number or roman numeral near the top or bottom edge, so PDF page 3 can be printed page "1"), extraction method, scanned flag, OCR confidence, size in points, image reference, warnings.

**Coordinates**: PDF points, origin top-left, for text, OCR, tables and citations alike. `bbox_norm` divides by page size so a viewer can draw on an image of any resolution. Rotated pages are normalised with the page rotation matrix.

Reliability:

* **Large files**: one page is parsed at a time from a temp file copied out of storage. Nothing holds the whole document. A synthetic 554-page PDF parses in about 46 s with a peak process size of about 240 MiB (the test process also builds the PDF).
* **Progress**: `pages_done`, `page_count`, `progress_pct` and the job's `progress` update every `PAGE_COMMIT_BATCH` pages.
* **Idempotency**: one active parsing job per version (partial unique index). The Celery task id equals the job id. A parsed version is a no-op. `force=true` discards and rebuilds. Pages are unique per version.
* **Resume and retry**: a retry skips pages already committed. Temporary failures (storage, database) release the claim and Celery retries with exponential backoff, up to `PARSE_MAX_RETRIES`; then the version is marked `failed`. `acks_late` plus a visibility timeout longer than the time limit covers worker crashes. A claim whose heartbeat is older than `PROCESSING_STALE_SECONDS` can be taken over.
* **Failure reporting**: a corrupt, encrypted or empty file fails immediately with a readable `parse_error`, a failed job, and an audit event. A single unparseable page is recorded on the page (`failed`) and as a warning; the document still completes. Low OCR confidence (below 0.6) adds a warning.
* **Queue outage**: the upload still succeeds with status `uploaded`; `POST /document-versions/{id}/reprocess` queues it later.

### Confidentiality and the AI boundary (`app/ai/`)

* `ai/classification.py` is the single rule set. Policy, exposure, and the two internal templates are `restricted`. Uploaders cannot make them public, and nothing relaxes a classification.
* **Restricted documents are parsed by local deterministic code only**, including OCR. The parsing pipeline does not import the AI package (tested).
* `ai/gateway.py` is the only route to a provider. It re-reads classification from the database at the moment of use, records blocked attempts as `ai.request_blocked` audit events, only accepts `AIPayload` objects that it alone can create, and serves text in bounded chunks (`AI_CHUNK_MAX_CHARS`) so a 554-page RHP is never one prompt. `GET /document-versions/{id}/search` (PostgreSQL full-text) lets extraction fetch only the relevant pages.
* Only `ai/gateway.py` may import `ai/providers.py`, and only `providers.py` may import an LLM SDK. A test scans the source tree for violations, so a future module cannot import a provider by accident.
* Database backstops: a `CHECK` on `documents` forces the restricted types to be restricted, and a trigger rejects any `extracted_field_candidates` row with `extractor='llm'` that points at a restricted document.
* `LLM_PROVIDER=none` is the only provider in Phase 2, so no data leaves the system. Adding one means writing an adapter in `providers.py`.

### Viewer API (all authenticated; `document:read` for everyone, `document:upload` for analysts and admins)

| Endpoint | Returns |
| --- | --- |
| `GET /cases/{id}/documents` | documents with versions, status, progress |
| `GET /documents/{id}`, `GET /document-versions/{id}` | metadata, classification, `ai_eligible`, latest job |
| `GET /document-versions/{id}/file` | the original file |
| `GET .../pages`, `.../pages/{n}` | page list; text, line boxes (`include_words=true` for word boxes) |
| `GET .../pages/{n}/image` | JPEG of the page |
| `GET .../pages/{n}/tables`, `GET .../tables` | table rows, columns, boxes |
| `GET .../citations?page=&text=` | page number, printed label, size, boxes in points and normalised, sha256 |
| `GET .../pages/{n}/region?bbox=` | text inside a rectangle (to verify a citation) |
| `GET .../search?q=` | pages matching a full-text query, with snippets |
| `POST .../reprocess?force=` | queue parsing again |

Spreadsheets, CSV and DOCX have no page coordinates; citing them by table cell comes with the extraction phase.

### Assumptions to confirm with the bank

* The **anchor allocation letter** is classed public (anchor books are published by the exchanges). If the bank treats it as confidential, add `ANCHOR_LETTER` to `RESTRICTED_TYPE_VALUES` in `models/documents.py` and add a migration.
* The two **templates** are classed restricted because they are internal bank formats.

### Limits of Phase 2

* OCR is English only (`OCR_LANG`). Hindi or other scripts need extra Tesseract language packs.
* Tables on scanned pages are not extracted (OCR text and word boxes are kept). Borderless tables on text pages use pdfplumber's text strategy and should be checked.
* No deskew step. Rotated scans are handled only if the PDF carries the rotation.
* No antivirus scan. Signature and archive checks reduce risk but do not replace one.
* The 554-page figure is a synthetic benchmark. Real RHPs have heavier graphics and tables; expect slower pages.
* No LLM provider is wired in, and extraction accuracy is not measured.

## Storage

`StorageBackend` (`put` with optional `overwrite=False`, `get`, `get_to_file`, `exists`, `delete`, `check`; streams, not buffers) hides where bytes live. `STORAGE_BACKEND=local` writes under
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
* Extraction, validation, calculation, policy evaluation, review workflow and file generation are not implemented. The schema is ready for them. The vault has no frontend yet (API only).
* Extraction accuracy and time saved are not measured. Nothing in this repo claims otherwise.
* Policy thresholds in `config/policies/` are transcribed from the deck, have no clause references, and must be checked against the scanned policy and approved before use.
* Only the development stack was run end to end. The production override builds and validates but was not started.

## Roadmap

1. **Phase 1 (this repo):** foundation.
2. **Phase 2 (done):** vault: upload, checksum, PyMuPDF/pdfplumber text, Tesseract OCR, restricted-document boundary, viewer API. As-of date lock enforcement is still to do.
3. Extract and validate: schema-checked LLM extraction of public text, source hierarchy, unit, period and total checks.
4. Calculate and check: Decimal calculations, policy YAML approval, seven mandatory checks, maximum application.
5. Review: exception inbox, change-impact preview, versioned corrections.
6. Generate: IPO working `.xlsx`, IC note `.docx`, exception report `.xlsx`, audit log `.csv`.
