#!/usr/bin/env bash
# End-to-end smoke test against a running stack (docker compose up). Needs curl and python3.
# Uses the development demo accounts; the password is read from .env.
set -euo pipefail
cd "$(dirname "$0")/../.."

API="${API_URL:-http://localhost:${BACKEND_PORT:-8000}}"
WEB="${WEB_URL:-http://localhost:${FRONTEND_PORT:-5173}}"
PASSWORD="${DEMO_ACCOUNT_PASSWORD:-$(grep -E '^DEMO_ACCOUNT_PASSWORD=' .env | cut -d= -f2-)}"
fail=0
ok()   { echo "  ok    $1"; }
bad()  { echo "  FAIL  $1"; fail=1; }
check() { # check "name" expected actual
  if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (expected $2, got $3)"; fi
}
json() { python3 -c "import sys,json; print(json.load(sys.stdin)$1)"; }
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
login() { curl -s -X POST "$API/api/v1/auth/login" -d "username=$1@demo.example.com" --data-urlencode "password=$PASSWORD" | json "['access_token']"; }

echo "Health"
check "GET /health/live" 200 "$(code "$API/health/live")"
check "GET /health/ready" 200 "$(code "$API/health/ready")"
check "Swagger UI /docs" 200 "$(code "$API/docs")"
check "OpenAPI /openapi.json" 200 "$(code "$API/openapi.json")"

echo "Frontend"
check "GET / (SPA)" 200 "$(code "$WEB/")"
check "frontend proxies /api to the backend (401 unauthenticated)" 401 "$(code "$WEB/api/v1/cases")"
check "POST login via frontend proxy" 200 "$(code -X POST "$WEB/api/v1/auth/login" -d "username=analyst@demo.example.com" --data-urlencode "password=$PASSWORD")"

echo "Authentication and roles"
check "anonymous cannot list cases" 401 "$(code "$API/api/v1/cases")"
check "bad password rejected" 401 "$(code -X POST "$API/api/v1/auth/login" -d "username=analyst@demo.example.com&password=wrong-password-1")"
ANALYST=$(login analyst); REVIEWER=$(login reviewer); ADMIN=$(login admin)
auth() { echo "Authorization: Bearer $1"; }
BODY='{"issuer_name":"Smoke Test Ltd","as_of_date":"2026-10-14"}'
check "reviewer cannot create a case" 403 "$(code -X POST "$API/api/v1/cases" -H "$(auth "$REVIEWER")" -H 'Content-Type: application/json' -d "$BODY")"
check "analyst cannot list users" 403 "$(code "$API/api/v1/users" -H "$(auth "$ANALYST")")"
check "admin can list users" 200 "$(code "$API/api/v1/users" -H "$(auth "$ADMIN")")"

echo "IPO case create and retrieve"
CASE_ID=$(curl -s -X POST "$API/api/v1/cases" -H "$(auth "$ANALYST")" -H 'Content-Type: application/json' -d "$BODY" | json "['id']")
check "analyst creates a case" 36 "${#CASE_ID}"
check "reviewer retrieves it" "Smoke Test Ltd" "$(curl -s "$API/api/v1/cases/$CASE_ID" -H "$(auth "$REVIEWER")" | json "['issuer_name']")"
check "audit trail has case.created" "case.created" "$(curl -s "$API/api/v1/cases/$CASE_ID/audit-events" -H "$(auth "$REVIEWER")" | json "[0]['action']")"

echo "Worker"
WORKER=$(docker compose ps --format '{{.Service}} {{.Health}}' 2>/dev/null | awk '$1=="worker"{print $2}')
check "celery worker healthy" healthy "${WORKER:-unknown}"

echo "Document pipeline (real worker, OCR, tables, citations)"
if docker compose exec -T backend python tests/smoke_documents.py; then ok "document pipeline"; else bad "document pipeline"; fi

echo "Extraction (real worker; skipped when LLM_PROVIDER=none)"
if docker compose exec -T backend python tests/smoke_extraction.py; then ok "extraction"; else bad "extraction"; fi

[ "$fail" = 0 ] && echo "Smoke test passed" || { echo "Smoke test FAILED"; exit 1; }
