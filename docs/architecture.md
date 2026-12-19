# TraceIPO architecture (Phases 1 to 3)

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
| `extraction:read` | yes | yes | yes |
| `extraction:run`, `input:enter` | yes | no | yes |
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
| `extracted_field_candidates` | What an extractor proposed, with raw and normalised values, unit, period, page, evidence, box, checks, provider and model. Append-only. Never used in calculations directly |
| `verified_field_versions` | Immutable, versioned accepted values with source page, reason and verifier. A correction adds a version and links `supersedes_id`; the original is kept |
| `calculated_metrics` | Decimal outputs tied to a case version, with formula and input references |
| `policy_versions`, `policy_rules` | Versioned rules with clause references. Status `draft` until a person approves |
| `compliance_results` | Per case version and rule: pass, fail, conditional, manual review, binding, monitor |
| `exceptions`, `review_decisions` | Ranked inbox items and the decisions that resolve them. `review_decisions.reason` is `NOT NULL` |
| `audit_events` | **Append-only**: a database trigger rejects `UPDATE` and `DELETE` |
| `extraction_runs`, `llm_calls` | One row per field-group run (provider, model, tokens, latency, cost, pages sent, retrieval scores) and per model request |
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
* `LLM_PROVIDER=none` is the default, so no data leaves the system. Phase 3 adds the Bedrock and mock providers (see below). A new provider is an adapter in `providers.py`.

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

## Evidence-backed extraction (Phase 3)

**AI finds, code verifies and calculates, people decide.** The model reads a few excerpts and reports what is
printed. Everything after that is deterministic code.

```mermaid
flowchart LR
  P[Parsed pages] --> R[Retrieve pages for one field group]
  R --> B[Batch within a character budget]
  B --> G[AI gateway: public documents only, size cap]
  G --> M[Provider: Bedrock or mock]
  M --> V[Pydantic schema check + one repair try]
  V --> C[Citation verifier + normaliser]
  C --> S[(New candidates, append-only)]
```

### Field registry (`config/extraction/fields.yaml`)

Validated at load (`extraction/registry.py`). Each group lists its document types, retrieval hints (keywords, headings,
table hints) and fields (type, canonical unit, period rule, single or multiple, row sub-fields). `schema_version` and each
group's definition feed the cache key.

| Group | Fields |
| --- | --- |
| `issuer_profile` | company name, industry, sector, business description, promoters, strengths, material risk factors |
| `issue_terms` | IPO type, opening and closing dates, price band (lower, upper), face value, lot size |
| `issue_size_capital` | fresh issue, offer for sale and total size (amount and shares), pre- and post-issue shares |
| `issue_objects_managers` | objects of the issue, lead managers |
| `financials_restated` | revenue, EBITDA, PAT, net worth, total assets, borrowings, operating cash flow, EPS, per annual or interim period |
| `peer_comparison` | one record per listed peer row |
| `anchor_allocation` | allocation amount and price, number of investors, shares allocated, anchor portion size, investor-wise rows |
| `exposure_inputs` (**deterministic**) | exposure as-on date, total capital market exposure, limit, industry/group exposure, annual limit utilised |
| `policy_inputs` (**form**) | policy thresholds and exposure headroom, entered by a person from the approved policy |

### Retrieval (`extraction/retrieval.py`)

1. PostgreSQL full-text search over all pages of the document shortlists up to `EXTRACTION_FTS_CANDIDATES` pages without loading text.
2. The shortlist is re-ranked on headings (short upper-case lines), keyword frequency, table headers that match the group's hints,
   and a penalty for contents pages. A table's next page is added. `always_pages` pins pages such as the cover.
3. The best pages are kept within `EXTRACTION_MAX_PROMPT_CHARS` per request and `EXTRACTION_MAX_BATCHES_PER_GROUP` requests;
   the lowest-scoring pages drop first and the run records that it was truncated.
4. Documents of four pages or fewer (an advertisement, a letter) are sent whole.

Why it matters: on the synthetic 554-page RHP the seven groups together sent 18 distinct pages in 6 requests, 2.6% of the text,
and the largest request was 19k characters. The AI gateway also refuses any request over its cap, so no caller can send a whole document.
Semantic (embedding) retrieval is an extension point (`Retriever`); it is not built.

### What the model returns and what code does with it

The model answers through a forced tool call whose JSON schema is generated from the same Pydantic models that validate it. For each field:
`found`, and items of `raw_value` (as printed), `unit` and `period` (as printed), and `evidence` (page number and a verbatim quote).
An invalid answer gets one repair attempt that names the problem (never the document text); a second failure is recorded and the fields stay missing.

Then, with no model involved (`extraction/candidates.py`, `verifier.py`, `normalize.py`):

| Check | Rule |
| --- | --- |
| Citation | The quote must be on the cited page as an exact word sequence, or (OCR) a close match with identical digits. A quote found on another retrieved page corrects the page and is flagged. Quotes under 2 words or over 800 characters fail. Bounding boxes come from the stored page layout |
| Value in evidence | The printed value must appear character for character inside the quote. Values the model computed, rounded or recalled from memory fail |
| Placeholders | `[●]`, dashes, blank and "n/a" are the absence of a value: status `missing` |
| Instruction text | A quote that reads like an instruction to an AI is never accepted as evidence. A page that contains such text downgrades its results to `needs_review` |
| Units | Money in crore needs a scale word (crore, lakh, million, billion) that appears on the cited page. Conversion to INR crore is code. No scale found means no number, flagged. Nothing assumes "million" |
| Periods | Normalised to `FY2025` or `3M_ENDED_2026-06-30`. A period whose years or months are not on the cited page is flagged |
| Types | Numbers (Indian grouping, brackets as negatives), whole numbers, percentages in range, dates (day-first), enums by keyword rules |
| Confidence | Weighted share of checks that passed (citation, exact match, page, value in evidence, parse, unit, period, OCR quality, box). A failed critical check caps it at 0.3. The model's own confidence is not used |

**Validation status**: `verified`, `needs_review`, `unsupported` (citation or value could not be found: the raw text is kept for audit and no normalised value is stored), `invalid`, `missing`.
Unsupported claims are not counted as found fields.

### Storage, caching, tracking

* **Append-only**: `extracted_field_candidates` rows are never updated or deleted (trigger). Only the workflow `status` may change. Every run adds rows with the run id, provider, model id, prompt version and schema version. The default view shows the latest run per document and group; `latest_only=false` shows history.
* **Cache**: key = SHA-256 of (document checksum, field-schema version and group definition, provider, model id, prompt text fingerprint and version, temperature, retrieval and budget settings). A hit copies the candidates as new rows (page ids re-pointed at the new version) and makes no model call. Failed runs are never cached. `refresh=true` bypasses it. Mock and real answers never share a key.
* **Tracking**: `extraction_runs` (tokens, latency, requests, failures, estimated cost, pages sent, retrieval scores) and `llm_calls` (one row per request, with error code, tokens, latency, cost, prompt hash and the structured answer). `GET /cases/{id}/extraction-usage` sums them by provider and model. Cost uses `config/extraction/pricing.yaml`; a model without a price gets no estimate. The prices shipped are third-party figures and must be checked against the AWS price list.

### Providers (`app/ai/`)

* `types.py`: shared types, safe to import anywhere. `providers.py` and `gateway.py` stay gateway-only (a test checks).
* **Bedrock** (`LLM_PROVIDER=bedrock`): Converse API with a forced tool call (`toolChoice`), temperature 0, our own retry loop (throttling, timeouts and 5xx retried with exponential backoff and jitter; access and validation errors are not), truncated answers (`max_tokens`) and answers without a tool call rejected. Default model `in.anthropic.claude-sonnet-5`, the India geographic inference profile, which keeps inference within ap-south-1 and ap-south-2 ([AWS announcement](https://aws.amazon.com/blogs/machine-learning/amazon-bedrock-expands-claude-model-availability-to-india-cross-region-inference/)). `BEDROCK_REGION` has no default: set the approved region. Models used here must support Converse tool use with `toolChoice` (Anthropic Claude and Amazon Nova do).
* **Mock** (`LLM_PROVIDER=mock`): a rule-based test double. It is **not real extraction**. Every run and candidate it makes is `is_mock=true`, `provider='mock'`, `model_id='mock-llm-v1'`; the API reports `mode: "mock"`; `include_mock=false` filters it out; `GET /extraction/provider` says which provider is active; and the setting is refused when `ENVIRONMENT=production`.
* `python -m app.scripts.bedrock_check [--invoke]` lists what the region offers, checks `BEDROCK_MODEL_ID`, and optionally makes one tiny tool call.

### Restricted inputs

Policy and exposure documents never go to a model (gateway check, database constraints, no extraction route). Their inputs come from:

* **Deterministic parsing** (`POST /document-versions/{id}/deterministic-extraction`): label patterns from the registry are matched against the parsed tables. No match leaves the field missing. Several rows with different values are all stored and flagged `needs_review`. Values pass through the same citation check and unit conversion.
* **Structured forms** (`POST /cases/{id}/manual-inputs`): a person enters the value, its unit, and a source (document page with a verified quote, or a description). The entry is stored as `needs_review` for a second person. Model-read fields cannot be entered this way.

### API (Phase 3)

`GET /extraction/registry`, `GET /extraction/provider`, `POST /document-versions/{id}/extractions`, `POST /document-versions/{id}/deterministic-extraction`,
`GET /document-versions/{id}/extractions`, `GET /extraction-runs/{id}`, `GET /cases/{id}/extraction-candidates`, `GET /extraction-candidates/{id}`,
`GET /cases/{id}/extraction-fields` (usable values by field and period, conflicts, unresolved fields), `GET /cases/{id}/extraction-usage`, `POST /cases/{id}/manual-inputs`.
Analysts and admins run extraction and enter inputs; reviewers read.

### Limits of Phase 3

* **Not run against live Bedrock.** There were no AWS credentials. The request and response handling is tested against botocore's validation of the real Bedrock service model (Stubber), and the availability script is ready, but the first real call is still to do. Check that the model accepts the schema and `toolChoice`, and that the first outputs look right.
* **Accuracy is unmeasured.** The mock reads text with simple rules, and its tests prove the pipeline (retrieval, validation, verification, storage), not model quality. Measure extraction against a labelled set of past IPO documents before relying on it.
* The verifier proves that a value is printed where the model says it is. It cannot prove that it is the *right* value (for example, an unrelated number that happens to sit in the same quote). That is why results stay candidates until a person verifies them.
* A hostile page with a plausible fake line and no instruction-like wording looks like any other text to code. Instruction-like pages are downgraded and conflicts between values are shown, but a person decides.
* Tables on scanned pages are not read as tables; OCR text and boxes are used. Period and date normalisers cover the patterns in the tests; others are flagged, not guessed.
* `business_description` and strengths must be verbatim passages, not summaries. A summary would not be verifiable.
* Exposure label patterns are generic guesses. They need adjusting to the bank's real exposure file.
* No frontend for any of this yet. Semantic retrieval is not built.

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
3. **Phase 3 (done, mock-tested; not yet run on live Bedrock):** schema-checked extraction of public text with verified citations. Cross-source validation (source hierarchy, totals) is the next part.
4. Calculate and check: Decimal calculations, policy YAML approval, seven mandatory checks, maximum application.
5. Review: exception inbox, change-impact preview, versioned corrections.
6. Generate: IPO working `.xlsx`, IC note `.docx`, exception report `.xlsx`, audit log `.csv`.
