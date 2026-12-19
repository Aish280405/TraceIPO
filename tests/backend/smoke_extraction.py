"""Live-stack check of extraction: real API, real Celery worker. Needs LLM_PROVIDER=mock (or bedrock) in .env.
Run inside the backend container:  docker compose exec -T backend python tests/smoke_extraction.py
With LLM_PROVIDER=none it prints a notice and exits 0. Uses SYNTHETIC documents only."""

import os
import sys
import time
import uuid

import httpx

sys.path.insert(0, os.path.dirname(__file__))
import synthetic_rhp as R  # noqa: E402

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


def wait(c: httpx.Client, h: dict, url: str, done: tuple[str, ...], timeout: int = 180) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = c.get(url, headers=h).json()
        if body.get("processing_status", body.get("status")) in done:
            return body
        time.sleep(1)
    raise TimeoutError(url)


with httpx.Client(base_url=BASE, timeout=60) as c:
    analyst, reviewer = login(c, "analyst"), login(c, "reviewer")
    prov = c.get("/api/v1/extraction/provider", headers=analyst).json()
    print(f"Extraction provider: {prov['provider']} ({prov['model_id']})  {prov['note']}")
    if prov["provider"] == "none":
        print("LLM_PROVIDER=none: skipping the extraction smoke test.")
        sys.exit(0)

    case = c.post("/api/v1/cases", headers=analyst, json={"issuer_name": f"Synthetic Extraction {uuid.uuid4().hex[:6]}", "as_of_date": "2026-10-14"}).json()
    cid = case["id"]

    def up(data: bytes, name: str, doc_type: str) -> dict:
        r = c.post(f"/api/v1/cases/{cid}/documents", headers=analyst, files={"file": (name, data, "application/octet-stream")},
                   data={"doc_type": doc_type, "source_owner": "Synthetic Issuer"})
        r.raise_for_status()
        return wait(c, analyst, f"/api/v1/document-versions/{r.json()['id']}", ("parsed", "failed"))

    rhp, ad, exposure = up(R.make_rhp(), "rhp.pdf", "rhp"), up(R.make_price_band_ad(), "ad.pdf", "price_band_ad"), up(R.make_exposure_xlsx(), "exp.xlsx", "exposure_summary")
    check("documents parsed", all(d["processing_status"] == "parsed" for d in (rhp, ad, exposure)))

    print("Extraction by the Celery worker")
    runs = c.post(f"/api/v1/document-versions/{rhp['id']}/extractions", headers=analyst, json={"groups": ["issue_terms", "financials_restated"]}).json()
    done = [wait(c, analyst, f"/api/v1/extraction-runs/{r['id']}", ("succeeded", "partial", "failed", "cached")) for r in runs]
    check("runs finished", all(r["status"] in ("succeeded", "cached") for r in done), str([(r["group_key"], r["status"], r["error"]) for r in done]))
    cands = c.get(f"/api/v1/cases/{cid}/extraction-candidates", headers=reviewer, params={"limit": 500}).json()["items"]
    by = {}
    for x in cands:
        by.setdefault(x["field_key"], []).append(x)
    pat = {x["period"]: x for x in by.get("pat", []) if x["validation_status"] == "verified"}
    check("PAT found for three periods, converted by code", set(pat) == {"FY2026", "FY2025", "3M_ENDED_2026-06-30"} and pat["3M_ENDED_2026-06-30"]["value_numeric"].startswith("-17.7"), str(pat))
    check("every verified result cites a page and a box", all(x["page_number"] and x["bbox"] and x["evidence"] for v in by.values() for x in v if x["validation_status"] == "verified"))
    check("RHP price band left missing, not invented", [x["validation_status"] for x in by["price_band_upper"]] == ["missing"])
    if prov["is_mock"]:
        check("results are labelled mock", all(x["mode"] == "mock" and x["is_mock"] for x in cands))

    ad_run = c.post(f"/api/v1/document-versions/{ad['id']}/extractions", headers=analyst, json={"groups": ["issue_terms"]}).json()[0]
    wait(c, analyst, f"/api/v1/extraction-runs/{ad_run['id']}", ("succeeded", "cached"))
    upper = [x for x in c.get(f"/api/v1/cases/{cid}/extraction-candidates", headers=reviewer, params={"field_key": "price_band_upper"}).json()["items"] if x["validation_status"] == "verified"]
    check("price band 700 read from the scanned ad", len(upper) == 1 and upper[0]["raw_value"] == "700" and upper[0]["document_version_id"] == ad["id"])

    print("Cache, restriction, usage")
    again = c.post(f"/api/v1/document-versions/{rhp['id']}/extractions", headers=analyst, json={"groups": ["issue_terms"]}).json()[0]
    check("repeat request answered from cache", again["status"] == "cached" and again["requests"] == 0)
    blocked = c.post(f"/api/v1/document-versions/{exposure['id']}/extractions", headers=analyst, json={})
    check("restricted exposure file refused for model extraction", blocked.status_code == 403 and blocked.json()["error"]["code"] == "restricted_content")
    det = c.post(f"/api/v1/document-versions/{exposure['id']}/deterministic-extraction", headers=analyst, json={"group": "exposure_inputs"})
    check("exposure file read deterministically", det.status_code == 201 and det.json()["provider"] == "parser" and det.json()["fields_found"] >= 3, det.text[:200])
    usage = c.get(f"/api/v1/cases/{cid}/extraction-usage", headers=reviewer).json()
    check("usage is tracked", any(u["requests"] >= 3 and u["input_tokens"] > 0 for u in usage), str(usage))
    check("reviewer cannot run extraction", c.post(f"/api/v1/document-versions/{rhp['id']}/extractions", headers=reviewer, json={}).status_code == 403)

print("Extraction smoke test " + ("FAILED" if failures else "passed"))
sys.exit(1 if failures else 0)
