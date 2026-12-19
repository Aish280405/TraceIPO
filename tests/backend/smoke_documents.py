"""Live-stack check of the document pipeline: real API, real Celery worker, real Tesseract.
Run inside the backend container:  docker compose exec -T backend python tests/smoke_documents.py
Uses SYNTHETIC documents only."""

import os
import sys
import time
import uuid

import httpx

sys.path.insert(0, os.path.dirname(__file__))
import synthetic as S  # noqa: E402

BASE = os.environ.get("API_URL", "http://localhost:8000")
PASSWORD = os.environ["DEMO_ACCOUNT_PASSWORD"]
failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}{'  ' + detail if detail and not ok else ''}")
    failures += 0 if ok else 1


def login(c: httpx.Client, who: str) -> dict:
    r = c.post("/api/v1/auth/login", data={"username": f"{who}@demo.example.com", "password": PASSWORD})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def wait_parsed(c: httpx.Client, h: dict, vid: str, timeout: int = 180) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = c.get(f"/api/v1/document-versions/{vid}", headers=h).json()
        if v["processing_status"] in ("parsed", "failed"):
            return v
        time.sleep(1)
    raise TimeoutError(f"version {vid} still {v['processing_status']}")


with httpx.Client(base_url=BASE, timeout=60) as c:
    analyst, reviewer = login(c, "analyst"), login(c, "reviewer")
    run = uuid.uuid4().hex[:6]
    case = c.post("/api/v1/cases", headers=analyst, json={"issuer_name": f"Synthetic Smoke {run}", "as_of_date": "2026-10-14"}).json()

    def up(data: bytes, name: str, doc_type: str, h: dict = analyst) -> httpx.Response:
        return c.post(
            f"/api/v1/cases/{case['id']}/documents",
            headers=h,
            files={"file": (name, data, "application/octet-stream")},
            data={"doc_type": doc_type, "source_owner": "Synthetic Issuer"},
        )

    print("Upload and parse (Celery worker)")
    text_pdf = S.make_text_pdf()
    r = up(text_pdf, "text.pdf", "rhp")
    check("text PDF accepted", r.status_code == 201, r.text)
    v = r.json()
    check("queued for the worker, not parsed inline", v["processing_status"] in ("queued", "processing", "parsed"))
    v = wait_parsed(c, analyst, v["id"])
    check("text PDF parsed by the worker", v["processing_status"] == "parsed" and v["pages_done"] == 4, str(v))
    check("job succeeded", v["job"]["status"] == "succeeded")

    scan = wait_parsed(c, analyst, up(S.make_scanned_pdf(), "scan.pdf", "rating_rationale").json()["id"])
    pages = c.get(f"/api/v1/document-versions/{scan['id']}/pages", headers=reviewer).json()["items"]
    check("scanned PDF OCR'd", scan["processing_status"] == "parsed" and all(p["extraction_method"] == "tesseract_ocr" for p in pages))
    page1 = c.get(f"/api/v1/document-versions/{scan['id']}/pages/1", headers=reviewer).json()
    check("OCR text correct", S.PRICE_BAND_TEXT in page1["text"])

    table = wait_parsed(c, analyst, up(S.make_table_pdf(), "table.pdf", "rhp").json()["id"])
    tables = c.get(f"/api/v1/document-versions/{table['id']}/tables", headers=reviewer).json()
    check("financial table extracted", len(tables) == 1 and tables[0]["rows"] == S.TABLE_ROWS)

    print("Duplicates, citations, restriction")
    dup = up(text_pdf, "same-bytes.pdf", "rhp")
    check("duplicate rejected (409)", dup.status_code == 409 and dup.json()["error"]["code"] == "duplicate_document")
    cit = c.get(f"/api/v1/document-versions/{v['id']}/citations", headers=reviewer, params={"page": 1, "text": S.PRICE_BAND_TEXT}).json()
    bbox = cit["matches"][0]["bbox"]
    check("citation bbox on the right line", abs(bbox[0] - 72) < 3 and 125 < bbox[1] < 135, str(bbox))
    img = c.get(f"/api/v1/document-versions/{v['id']}/pages/1/image", headers=reviewer)
    check("page image served", img.status_code == 200 and img.headers["content-type"] == "image/jpeg")

    policy = up(S.make_scanned_pdf(pages=1), "policy.pdf", "policy").json()
    check("policy is restricted and not AI eligible", policy["confidentiality"] == "restricted" and policy["ai_eligible"] is False)
    check("policy parsed locally", wait_parsed(c, analyst, policy["id"])["processing_status"] == "parsed")
    check("reviewer cannot upload", up(S.make_text_pdf(("9",)), "r.pdf", "rhp", reviewer).status_code == 403)
    check("anonymous cannot read", c.get(f"/api/v1/document-versions/{v['id']}").status_code == 401)

print("Document pipeline smoke test " + ("FAILED" if failures else "passed"))
sys.exit(1 if failures else 0)
