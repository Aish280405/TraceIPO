"""End to end through the API with the MOCK provider: retrieval, validation, verification, storage, caching.
These prove the pipeline's behaviour, not model quality. The mock reads text with simple rules."""

import re
import uuid
from decimal import Decimal

import pytest
import synthetic_rhp as R
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.documents.locate import norm
from app.models import DocumentPage, ExtractedFieldCandidate

OFFER_PAGE, FIN_PAGE = 8, 16  # 1-based pages of the synthetic RHP


def collapse(s: str) -> str:
    return re.sub(r"\s+", "", s or "").casefold()


@pytest.fixture
def rhp(upload):
    v = upload(R.make_rhp(), "rhp.pdf", "rhp", source_owner="Synthetic Issuer").json()
    assert v["processing_status"] == "parsed", v
    return v


@pytest.fixture
def by_field(candidates):
    def _by(**params):
        out: dict[str, list[dict]] = {}
        for c in candidates(**params):
            out.setdefault(c["field_key"], []).append(c)
        return out

    return _by


def squash(s: str) -> str:
    """Words reduced to letters and digits, so punctuation and layout do not matter."""
    return "".join(n for n in (norm(t) for t in s.split()) if n)


def usable(items):
    return [c for c in items if c["validation_status"] in ("verified", "needs_review")]


# ---- the acceptance path --------------------------------------------------------------------------------------
def test_structured_fields_are_extracted_and_every_one_traces_to_its_page(client, case_ctx, rhp, mock_llm, extract, by_field):
    r = extract(rhp["id"])
    assert r.status_code == 202, r.text
    runs = r.json()
    assert {x["group_key"] for x in runs} == {"issuer_profile", "issue_terms", "issue_size_capital", "issue_objects_managers", "financials_restated", "peer_comparison", "anchor_allocation"}
    assert all(x["status"] == "succeeded" for x in runs)

    fields = by_field()
    h = case_ctx["headers"]
    traced = 0
    for key, items in fields.items():
        for c in usable(items):
            # Every usable result carries the full evidence record.
            assert c["document_id"] and c["document_version_id"] == rhp["id"]
            assert c["page_index"] == c["page_number"] - 1 and c["page_number"] >= 1
            assert c["evidence"] and c["bbox"]["bbox"] and c["bbox"]["coord_system"] == "pdf_points_top_left"
            assert c["extraction_method"] == "llm_structured" and c["model_id"] == "mock-llm-v1"
            assert c["prompt_version"] == "extract-v1" and c["schema_version"] == "1.0.0"
            assert c["validation_status"] in ("verified", "needs_review") and c["confidence_evidence"]["checks"]
            n = c["page_number"]
            assert c["printed_page_label"] == (["i", "ii"][n - 1] if n <= 2 else str(n - 2))  # the PDF's own numbering differs
            # 1. The evidence is on the cited page.
            page = client.get(f"/api/v1/document-versions/{c['document_version_id']}/pages/{c['page_number']}", headers=h).json()
            assert squash(c["evidence"]) in squash(page["text"]), (key, c["evidence"])
            # 2. Reading the cited rectangle gives back the value.
            x0, y0, x1, y1 = c["bbox"]["bbox"]
            region = client.get(f"/api/v1/document-versions/{rhp['id']}/pages/{c['page_number']}/region", headers=h,
                                params={"bbox": f"{x0 - 1},{y0 - 1},{x1 + 1},{y1 + 1}"}).json()["text"]  # fmt: skip
            expected = c["raw_value"] if not c["record_values"] else next(v for v in c["record_values"].values() if v)
            assert collapse(expected) in collapse(region), (key, expected, region)
            assert client.get(c["page_image_url"], headers=h).headers["content-type"] == "image/jpeg"
            traced += 1
    assert traced >= 35


def test_values_are_normalised_by_code_not_by_the_model(rhp, mock_llm, extract, by_field):
    extract(rhp["id"])
    f = by_field()
    one = lambda key, **kw: next(c for c in usable(f[key]) if all(c[k] == v for k, v in kw.items()))  # noqa: E731

    assert one("lot_size")["value_numeric"] == "20.00000000" or Decimal(one("lot_size")["value_numeric"]) == 20
    assert one("issue_open_date")["normalized_value"] == "2026-10-15" and one("issue_close_date")["normalized_value"] == "2026-10-19"
    assert one("ipo_type")["normalized_value"] == "book_built|fresh_issue|offer_for_sale"
    # Rs. million -> INR crore, with the unit the page printed kept alongside.
    total = one("total_issue_amount")
    assert (total["raw_value"], total["stated_unit"], total["unit"], total["currency"]) == ("7,000.00", "Rs. million", "INR crore", "INR")
    assert Decimal(total["value_numeric"]) == 700
    assert Decimal(one("fresh_issue_amount")["value_numeric"]) == 350
    # Share counts are the printed figures. Nothing was added up.
    assert (Decimal(one("pre_issue_shares")["value_numeric"]), Decimal(one("post_issue_shares")["value_numeric"])) == (52_282_100, 57_282_100)
    # Restated financials: one candidate per period, losses keep their sign, interim period is normalised.
    pat = {c["period"]: c for c in usable(f["pat"])}
    assert set(pat) == {"FY2026", "FY2025", "3M_ENDED_2026-06-30"}
    assert Decimal(pat["3M_ENDED_2026-06-30"]["value_numeric"]) == Decimal("-17.7") and pat["3M_ENDED_2026-06-30"]["raw_value"] == "(177.0)"
    assert pat["FY2026"]["period_raw"] == "Fiscal 2026" and pat["FY2026"]["stated_unit"] == "Rs. in million"
    assert Decimal(next(c for c in usable(f["revenue_from_operations"]) if c["period"] == "FY2026")["value_numeric"]) == 520
    eps = {c["period"]: c for c in usable(f["eps_basic"])}
    assert Decimal(eps["3M_ENDED_2026-06-30"]["value_numeric"]) == Decimal("-1.9") and eps["FY2026"]["unit"] == "INR per share"
    # Row-type fields keep each row as printed, with per-cell normalisation.
    peers = usable(f["peer_row"])
    assert [p["record_values"]["peer_name"] for p in peers] == [R.COMPANY, "Peer One Limited", "Peer Two Limited"]
    assert peers[1]["normalized_record"]["revenue_from_operations"] == {"raw": "9,800.0", "value": "980", "unit": "INR crore", "status": "ok"}
    assert peers[1]["normalized_record"]["pe_ratio"]["value"] == "32.4"
    assert "pe_ratio" not in peers[0]["normalized_record"]  # 'n/a' is not a number
    assert [c["raw_value"] for c in usable(f["promoters"])] == ["Raman Iyer", "Leela Menon"]
    assert [c["raw_value"] for c in usable(f["lead_managers"])] == ["Alpha Capital Limited", "Beta Securities Limited"]
    assert one("company_name")["page_number"] == 1  # the cover page is always considered


def test_unavailable_fields_stay_missing_and_nothing_is_inferred(rhp, mock_llm, extract, by_field, case_ctx, client):
    extract(rhp["id"])
    f = by_field()
    for key in ("price_band_lower", "price_band_upper", "ebitda", "business_description", "sector", "company_strengths"):
        rows = f[key]
        assert [c["validation_status"] for c in rows] == ["missing"], key
        assert rows[0]["raw_value"] is None and rows[0]["value_numeric"] is None and rows[0]["normalized_value"] is None
        assert rows[0]["page_number"] is None and rows[0]["evidence"] is None
        assert rows[0]["confidence_evidence"]["pages_searched"]  # we can say where we looked
    summary = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-fields", headers=case_ctx["headers"]).json()
    assert {"price_band_upper", "ebitda", "business_description"} <= set(summary["unresolved"])
    runs = client.get(f"/api/v1/document-versions/{rhp['id']}/extractions", headers=case_ctx["headers"]).json()
    terms = next(r for r in runs if r["group_key"] == "issue_terms")
    assert terms["fields_missing"] >= 2 and terms["fields_found"] + terms["fields_missing"] == terms["fields_requested"]


def test_price_band_comes_from_the_scanned_advertisement_when_the_rhp_leaves_it_blank(client, case_ctx, rhp, upload, mock_llm, extract, by_field):
    ad = upload(R.make_price_band_ad(), "fe-ad.pdf", "price_band_ad", publication_date="2026-10-12").json()
    assert ad["processing_status"] == "parsed"
    extract(rhp["id"], ["issue_terms"])
    extract(ad["id"], ["issue_terms"])
    fields = by_field()
    upper = usable(fields["price_band_upper"])
    assert len(upper) == 1 and upper[0]["raw_value"] == "700" and upper[0]["document_version_id"] == ad["id"]
    assert upper[0]["unit"] == "INR per share" and Decimal(upper[0]["value_numeric"]) == 700
    assert Decimal(usable(fields["price_band_lower"])[0]["value_numeric"]) == 665
    page = client.get(f"/api/v1/document-versions/{ad['id']}/pages/1", headers=case_ctx["headers"]).json()
    assert page["is_scanned"] and upper[0]["bbox"]["bbox"]  # located on an OCR'd page
    assert [c["validation_status"] for c in fields["price_band_upper"] if c["document_version_id"] == rhp["id"]] == ["missing"]  # the RHP's blank is recorded


def test_anchor_inputs_are_read_as_printed_not_computed(client, case_ctx, upload, mock_llm, extract, by_field):
    letter = upload(R.make_anchor_letter(), "anchor.pdf", "anchor_letter", publication_date="2026-10-14").json()
    r = extract(letter["id"])
    assert [x["group_key"] for x in r.json()] == ["anchor_allocation"]
    f = by_field()
    amount = usable(f["anchor_allocation_amount"])[0]
    assert (amount["raw_value"], Decimal(amount["value_numeric"]), amount["unit"]) == ("255.40", Decimal("255.4"), "INR crore")
    assert Decimal(usable(f["anchor_allocation_price"])[0]["value_numeric"]) == 700
    assert Decimal(usable(f["anchor_shares_allocated"])[0]["value_numeric"]) == 3_648_571
    count = usable(f["anchor_investor_count"])[0]
    assert Decimal(count["value_numeric"]) == 43 and count["unit"] == "count"  # the printed 43, although the table lists 3 rows
    rows = usable(f["anchor_investor_allocation"])
    assert len(rows) == 3 and rows[0]["normalized_record"]["shares_allocated"]["value"] == "400000"
    assert rows[0]["normalized_record"]["amount"] == {"raw": "28.00", "value": "28", "unit": "INR crore", "status": "ok"}
    assert [c["validation_status"] for c in f["anchor_portion_shares"]] == ["missing"]  # not printed, so not derived


# ---- append-only storage, caching, usage ------------------------------------------------------------------------
def test_new_runs_add_candidates_and_never_overwrite_earlier_ones(client, case_ctx, rhp, mock_llm, extract, db):
    extract(rhp["id"], ["issue_terms"])
    first = {c.id: (c.raw_value, c.source_text, c.value_numeric) for c in db.scalars(select(ExtractedFieldCandidate))}
    assert first
    extract(rhp["id"], ["issue_terms"], refresh=True)  # forces a second model pass
    db.expire_all()
    after = {c.id: (c.raw_value, c.source_text, c.value_numeric) for c in db.scalars(select(ExtractedFieldCandidate))}
    assert len(after) == 2 * len(first)
    assert all(after[k] == v for k, v in first.items())  # earlier rows are exactly as they were
    runs = {c.run_id for c in db.scalars(select(ExtractedFieldCandidate))}
    assert len(runs) == 2
    # Latest-only view shows one run's worth; the full history stays queryable.
    latest = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-candidates", headers=case_ctx["headers"]).json()["total"]
    everything = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-candidates", headers=case_ctx["headers"], params={"latest_only": "false"}).json()["total"]
    assert everything == 2 * latest == len(after)
    # The database itself refuses to rewrite evidence or delete rows; only the review status may change.
    victim = next(iter(first))
    for sql in ("UPDATE extracted_field_candidates SET raw_value = '999' WHERE id = :i", "UPDATE extracted_field_candidates SET source_text = 'x' WHERE id = :i",
                "DELETE FROM extracted_field_candidates WHERE id = :i"):  # fmt: skip
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text(sql), {"i": victim})
        db.rollback()
    db.execute(text("UPDATE extracted_field_candidates SET status = 'accepted' WHERE id = :i"), {"i": victim})
    db.commit()


def test_identical_requests_are_answered_from_cache_without_a_model_call(client, case_ctx, rhp, mock_llm, extract, candidates, db):
    first = extract(rhp["id"], ["issue_terms"]).json()[0]
    assert first["status"] == "succeeded" and first["requests"] == 1 and not first["from_cache"]
    calls_after_first = len(mock_llm.requests)
    n_first = len(candidates())

    second = extract(rhp["id"], ["issue_terms"]).json()[0]
    assert second["status"] == "cached" and second["from_cache"] and second["cached_from_run_id"] == first["id"]
    assert len(mock_llm.requests) == calls_after_first  # no model call
    assert (second["requests"], second["input_tokens"], Decimal(second["cost_usd"])) == (0, 0, 0)
    assert second["cache_key"] == first["cache_key"]
    copies = candidates(run_id=second["id"])
    assert len(copies) == n_first and all(c["from_cache"] for c in copies)
    assert {c["raw_value"] for c in copies} == {c["raw_value"] for c in candidates(run_id=first["id"])}

    third = extract(rhp["id"], ["issue_terms"], refresh=True).json()[0]  # refresh bypasses the cache
    assert third["status"] == "succeeded" and len(mock_llm.requests) == calls_after_first + 1
    assert db.scalar(select(func.count()).select_from(ExtractedFieldCandidate).where(ExtractedFieldCandidate.from_cache.is_(True))) == n_first


def test_cache_is_keyed_by_file_checksum_so_it_also_serves_the_same_file_in_another_case(client, case_ctx, rhp, mock_llm, extract, upload, db):
    extract(rhp["id"], ["issue_terms"])
    other = client.post("/api/v1/cases", json={"issuer_name": "Other", "as_of_date": "2026-10-14"}, headers=case_ctx["headers"]).json()
    v2 = upload(R.make_rhp(), "same-content-new-bytes.pdf", "rhp", case_id=other["id"]).json()  # new bytes -> new checksum
    calls = len(mock_llm.requests)
    run = extract(v2["id"], ["issue_terms"]).json()[0]
    assert run["status"] == "succeeded" and len(mock_llm.requests) == calls + 1  # a different file is not a cache hit


def test_a_cache_copy_points_at_the_new_document_versions_pages(client, case_ctx, rhp, mock_llm, extract, upload, db):
    """The same bytes uploaded to a second case: answers are copied and re-pointed at that case's own pages."""
    data = R.make_rhp()
    a = upload(data, "a.pdf", "rhp").json()
    other = client.post("/api/v1/cases", json={"issuer_name": "Other", "as_of_date": "2026-10-14"}, headers=case_ctx["headers"]).json()
    b = upload(data, "b.pdf", "rhp", case_id=other["id"]).json()
    assert a["sha256"] == b["sha256"]
    extract(a["id"], ["issue_terms"])
    run = extract(b["id"], ["issue_terms"]).json()[0]
    assert run["status"] == "cached"
    rows = list(db.scalars(select(ExtractedFieldCandidate).where(ExtractedFieldCandidate.run_id == run["id"])))
    assert rows and all(str(c.case_id) == other["id"] and str(c.document_version_id) == b["id"] for c in rows)
    for c in rows:
        if c.page_id:
            assert str(db.get(DocumentPage, c.page_id).document_version_id) == b["id"]


def test_usage_latency_failures_and_cost_are_tracked(client, case_ctx, rhp, mock_llm, extract):
    runs = extract(rhp["id"]).json()
    h = case_ctx["headers"]
    detail = client.get(f"/api/v1/extraction-runs/{runs[0]['id']}", headers=h).json()
    assert detail["calls"] and detail["calls"][0]["status"] == "ok"
    assert detail["calls"][0]["input_tokens"] > 0 and detail["calls"][0]["output_tokens"] > 0 and detail["calls"][0]["latency_ms"] >= 0
    assert detail["mode"] == "mock" and detail["is_mock"] is True and detail["provider"] == "mock"
    usage = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-usage", headers=h).json()
    assert len(usage) == 1
    u = usage[0]
    assert (u["provider"], u["is_mock"], u["failures"]) == ("mock", True, 0)
    assert u["runs"] == 7 and u["requests"] == sum(r["requests"] for r in runs) and u["input_tokens"] > 0
    assert Decimal(u["estimated_cost_usd"]) == 0  # mock inference costs nothing


def test_mock_extraction_is_clearly_labelled_everywhere(client, case_ctx, rhp, mock_llm, extract, candidates):
    extract(rhp["id"], ["issue_terms"])
    rows = candidates()
    assert rows and all(c["mode"] == "mock" and c["is_mock"] and c["provider"] == "mock" and c["model_id"] == "mock-llm-v1" for c in rows)
    assert candidates(include_mock="false") == []  # a consumer can exclude it with one flag
    summary = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-fields", headers=case_ctx["headers"], params={"include_mock": "false"}).json()
    assert summary["fields"] == []


def test_repeating_a_run_creates_no_false_conflict(client, case_ctx, rhp, mock_llm, extract):
    extract(rhp["id"], ["issue_terms"])
    extract(rhp["id"], ["issue_terms"], refresh=True)  # the same values again
    s = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-fields", headers=case_ctx["headers"]).json()
    # Only the latest run counts, so nothing is double-counted. The one conflict is lot size: the real page says 20 and the
    # injection page says 25. It is shown for a person to decide (see test_extraction_safety).
    assert {f["field_key"] for f in s["fields"] if f["conflict"]} == {"lot_size"}


# ---- access ----------------------------------------------------------------------------------------------------
def test_permissions_and_registry_endpoint(client, case_ctx, rhp, mock_llm, extract, make_user, login):
    reviewer = login(make_user("reviewer"))
    assert extract(rhp["id"], headers=reviewer).status_code == 403  # reviewers read; analysts run
    assert extract(rhp["id"], headers={}).status_code == 401
    extract(rhp["id"], ["issue_terms"])
    assert client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-candidates", headers=reviewer).status_code == 200
    assert client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-candidates").status_code == 401
    reg = client.get("/api/v1/extraction/registry", headers=reviewer).json()
    assert reg["schema_version"] == "1.0.0" and {g["mode"] for g in reg["groups"]} == {"llm", "deterministic", "form"}
    assert extract(uuid.uuid4(), headers=case_ctx["headers"]).status_code == 404


def test_extraction_needs_a_parsed_document_and_a_configured_provider(client, case_ctx, upload, extract, rhp):
    # No provider override here: the test environment has LLM_PROVIDER=none.
    r = extract(rhp["id"])
    assert r.status_code == 409 and "not configured" in r.json()["error"]["message"]


def test_group_must_exist_and_apply_to_the_document_type(client, case_ctx, rhp, upload, mock_llm, extract):
    assert extract(rhp["id"], ["no_such_group"]).status_code == 404
    ad = upload(R.make_price_band_ad(), "ad.pdf", "price_band_ad").json()
    r = extract(ad["id"], ["financials_restated"])
    assert r.status_code == 422 and "does not apply" in r.json()["error"]["message"]
    only = extract(ad["id"]).json()  # default: every applicable group
    assert {x["group_key"] for x in only} == {"issue_terms", "issue_objects_managers"}


def test_provider_status_endpoint_tells_real_from_mock(client, case_ctx, mock_llm):
    r = client.get("/api/v1/extraction/provider", headers=case_ctx["headers"]).json()
    assert (r["provider"], r["is_mock"], r["model_id"]) == ("mock", True, "mock-llm-v1") and "MOCK" in r["note"]
    from app.ai.providers import set_provider_override

    set_provider_override(None)
    off = client.get("/api/v1/extraction/provider", headers=case_ctx["headers"]).json()
    assert (off["provider"], off["is_mock"]) == ("none", False)
