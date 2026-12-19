"""MOCK LLM provider for automated tests and offline development. This is NOT real extraction.

It reads the excerpts it is given with simple regular expressions and table-row rules, and it only knows a
subset of fields. It is deliberately modest: tests use it to exercise retrieval, schema validation,
citation verification, caching and storage, not to measure model quality. Every run and candidate it
produces carries provider='mock' and is_mock=true. LLM_PROVIDER=mock is refused in production.

Tests may also pass a `handler` to script any behaviour, including wrong answers, to check that the
verifier catches them.
"""

import re
from collections.abc import Callable
from typing import Any

from app.ai.types import StructuredRequest, StructuredResponse

MOCK_MODEL_ID = "mock-llm-v1"
Handler = Callable[[StructuredRequest], dict[str, Any]]


class MockProvider:
    name = "mock"
    is_mock = True
    model_id = MOCK_MODEL_ID

    def __init__(self, handler: Handler | None = None):
        self.handler = handler or heuristic_handler
        self.requests: list[StructuredRequest] = []  # what a real model would have been sent

    def complete(self, payload: Any, instruction: str) -> str:
        return "mock"

    def complete_structured(self, request: StructuredRequest) -> StructuredResponse:
        self.requests.append(request)
        data = self.handler(request)
        in_tokens = (len(request.system) + len(request.instruction) + len(request.excerpts)) // 4
        out_tokens = len(str(data)) // 4
        return StructuredResponse(data, in_tokens, out_tokens, 1, self.model_id, "tool_use")


# ---- the built-in heuristic handler ---------------------------------------------------------------------------
def _pages(req: StructuredRequest) -> list[tuple[int, str]]:
    return [(n, t) for n, t in req.payload.pages]


def _item(page: int, quote: str, raw: str | None = None, unit: str | None = None, period: str | None = None, record: dict | None = None) -> dict:
    return {"raw_value": raw, "unit": unit, "period": period, "record": record, "evidence": {"page_number": page, "quote": quote.strip()}}


def _first(pages: list[tuple[int, str]], pattern: str, group: int = 1, flags: int = re.I) -> tuple[int, str, str] | None:
    for n, text in pages:
        m = re.search(pattern, text, flags)
        if m:
            return n, m.group(0), m.group(group)
    return None


def _table_rows(pages: list[tuple[int, str]]) -> list[tuple[int, list[str], list[str]]]:
    """(page, header cells, row cells) for every row of every rendered '[table]' block."""
    out = []
    for n, text in pages:
        for block in text.split("[table]")[1:]:
            rows = [[c.strip() for c in ln.split(" | ")] for ln in block.strip().splitlines() if " | " in ln]
            if len(rows) >= 2:
                out += [(n, rows[0], r) for r in rows[1:]]
    return out


def _unit_caption(text: str) -> str | None:
    m = re.search(r"\(\s*(₹|Rs\.?)\s*in\s+(million|crore|lakh)s?\s*\)", text, re.I)
    return m.group(0).strip("() ") if m else None


RULES: dict[str, Callable[[list[tuple[int, str]], StructuredRequest], list[dict]]] = {}


def rule(*keys: str):
    def deco(fn):
        for k in keys:
            RULES[k] = fn
        return fn

    return deco


@rule("company_name")
def _company_name(pages, req):
    hit = _first(pages, r"^\s*([A-Z][A-Za-z&.\- ]{3,60} Limited)\s*$", 1, re.M)
    return [_item(hit[0], hit[1], hit[2])] if hit else []


@rule("industry")
def _industry(pages, req):
    hit = _first(pages, r"Industry:\s*([^\n]+)")
    return [_item(hit[0], hit[1], hit[2])] if hit else []


@rule("promoters")
def _promoters(pages, req):
    hit = _first(pages, r"Our Promoters are ([^.\n]+)")
    if not hit:
        return []
    names = [n.strip() for n in re.split(r",| and ", hit[2]) if n.strip()]
    return [_item(hit[0], hit[1], n) for n in names]


@rule("lead_managers")
def _lead_managers(pages, req):
    hit = _first(pages, r"Book Running Lead Managers?:\s*([^\n]+)")
    if not hit:
        return []
    return [_item(hit[0], hit[1], n.strip()) for n in hit[2].split(",") if n.strip()]


@rule("ipo_type")
def _ipo_type(pages, req):
    hit = _first(pages, r"(Book Built Issue[^\n]{0,60})")
    return [_item(hit[0], hit[1], hit[2])] if hit else []


@rule("issue_open_date")
def _open(pages, req):
    hit = _first(pages, r"Bid/Issue Opens On:?\s*([A-Za-z]+,?\s+[A-Za-z]+\s+\d{1,2},\s+\d{4})")
    hit = hit or _first(pages, r"opens\s+(?:on\s+)?([A-Za-z]+\s+\d{1,2},\s+\d{4})")
    return [_item(hit[0], hit[1], hit[2])] if hit else []


@rule("issue_close_date")
def _close(pages, req):
    hit = _first(pages, r"Bid/Issue Closes On:?\s*([A-Za-z]+,?\s+[A-Za-z]+\s+\d{1,2},\s+\d{4})")
    hit = hit or _first(pages, r"closes\s+(?:on\s+)?([A-Za-z]+\s+\d{1,2},\s+\d{4})")
    return [_item(hit[0], hit[1], hit[2])] if hit else []


@rule("lot_size")
def _lot(pages, req):
    items = []
    for n, text in pages:  # every page that states a lot size, like a model reading all the excerpts
        m = re.search(r"(?:Bid Lot|Lot size):?\s*([\d,]+)\s+Equity Shares", text, re.I)
        if m:
            items.append(_item(n, m.group(0), m.group(1), "Equity Shares"))
    return items


@rule("face_value")
def _fv(pages, req):
    hit = _first(pages, r"face value of\s*(?:Rs\.?|₹)\s*(\d+)\s*each")
    return [_item(hit[0], hit[1], hit[2], "₹ per equity share")] if hit else []


def _price(which: int):
    def fn(pages, req):
        hit = _first(pages, r"Price Band:?\s*(?:₹|Rs\.?)\s*([\d,]+(?:\.\d+)?)\s*to\s*(?:₹|Rs\.?)\s*([\d,]+(?:\.\d+)?)", 0)
        if not hit:
            return []
        m = re.search(r"Price Band:?\s*(?:₹|Rs\.?)\s*([\d,]+(?:\.\d+)?)\s*to\s*(?:₹|Rs\.?)\s*([\d,]+(?:\.\d+)?)", hit[1], re.I)
        return [_item(hit[0], hit[1], m.group(which), "₹ per equity share")]

    return fn


RULES["price_band_lower"] = _price(1)
RULES["price_band_upper"] = _price(2)


def _offer_row(label: str, kind: str):
    """kind: 'amount' | 'shares', from rows of the form 'label | Up to N Equity Shares aggregating up to ₹ X million'."""

    def fn(pages, req):
        for n, _header, row in _table_rows(pages):
            if row and re.search(label, row[0], re.I) and len(row) > 1:
                quote = " ".join(row)
                if kind == "amount":
                    m = re.search(r"aggregating up to\s*(?:₹|Rs\.?)\s*([\d,]+\.?\d*)\s*(million|crore)", row[1], re.I)
                    if m:
                        return [_item(n, quote, m.group(1), f"Rs. {m.group(2)}")]
                else:
                    m = re.search(r"([\d,]+)\s+Equity Shares", row[1], re.I)
                    if m:
                        return [_item(n, quote, m.group(1), "Equity Shares")]
        return []

    return fn


RULES["total_issue_amount"] = _offer_row(r"^offer of equity shares", "amount")
RULES["total_issue_shares"] = _offer_row(r"^offer of equity shares", "shares")
RULES["fresh_issue_amount"] = _offer_row(r"fresh issue", "amount")
RULES["fresh_issue_shares"] = _offer_row(r"fresh issue", "shares")
RULES["ofs_amount"] = _offer_row(r"offer for sale", "amount")
RULES["ofs_shares"] = _offer_row(r"offer for sale", "shares")
RULES["pre_issue_shares"] = _offer_row(r"outstanding prior", "shares")
RULES["post_issue_shares"] = _offer_row(r"outstanding after", "shares")

_FIN_LABELS = {
    "revenue_from_operations": r"^revenue from operations",
    "ebitda": r"^ebitda",
    "pat": r"^profit(?:/\(loss\))? after tax|^profit for the (?:year|period)",
    "net_worth": r"^net worth",
    "total_assets": r"^total assets",
    "total_borrowings": r"^(?:total )?borrowings",
    "operating_cash_flow": r"^net cash (?:generated from|used in|from).*operating",
    "eps_basic": r"^earnings per share.*basic",
    "eps_diluted": r"^earnings per share.*diluted",
}


def _financial(key: str):
    def fn(pages, req):
        items = []
        for n, header, row in _table_rows(pages):
            if not re.search(_FIN_LABELS[key], row[0], re.I):
                continue
            page_text = dict(pages)[n]
            unit = "₹ per share" if key.startswith("eps") else _unit_caption(page_text)
            quote = " ".join(row)
            for col, period in enumerate(header[1:], start=1):
                if col < len(row) and re.search(r"\d", row[col]):
                    items.append(_item(n, quote, row[col], unit, period))
        return items

    return fn


for _k in _FIN_LABELS:
    RULES[_k] = _financial(_k)


@rule("peer_row")
def _peers(pages, req):
    items = []
    for n, header, row in _table_rows(pages):
        if not header or not re.search(r"name of (?:the )?company|peer", header[0], re.I):
            continue
        names = ["peer_name", "revenue_from_operations", "eps_basic", "pe_ratio", "ronw_percent", "nav_per_share"]
        keymap = {}
        for i, h in enumerate(header):
            hl = h.lower()
            key = (
                "peer_name" if i == 0 else "revenue_from_operations" if "revenue" in hl else "eps_basic" if "eps" in hl
                else "pe_ratio" if "p/e" in hl else "ronw_percent" if "ronw" in hl else "nav_per_share" if "nav" in hl else None
            )  # fmt: skip
            if key in names:
                keymap[i] = key
        record = {keymap[i]: row[i] for i in keymap if i < len(row)}
        items.append(_item(n, " ".join(row), None, _unit_caption(dict(pages)[n]), None, record))
    return items


@rule("anchor_allocation_amount")
def _anchor_amount(pages, req):
    hit = _first(pages, r"aggregate amount of\s*(?:₹|Rs\.?)\s*([\d,]+\.?\d*)\s*(crore|million)", 0)
    if not hit:
        return []
    m = re.search(r"(?:₹|Rs\.?)\s*([\d,]+\.?\d*)\s*(crore|million)", hit[1], re.I)
    return [_item(hit[0], hit[1], m.group(1), f"Rs. {m.group(2)}")]


@rule("anchor_allocation_price")
def _anchor_price(pages, req):
    hit = _first(pages, r"Anchor Investor Allocation Price[^\n]*?(?:₹|Rs\.?)\s*([\d,]+(?:\.\d+)?)\s*per Equity Share", 0)
    if not hit:
        return []
    m = re.search(r"(?:₹|Rs\.?)\s*([\d,]+(?:\.\d+)?)\s*per Equity Share", hit[1], re.I)
    return [_item(hit[0], hit[1], m.group(1), "₹ per equity share")]


@rule("anchor_investor_count")
def _anchor_count(pages, req):
    hit = _first(pages, r"(?:allocated to|to a total of)\s+(\d+)\s+Anchor Investors", 0)
    if not hit:
        return []
    return [_item(hit[0], hit[1], re.search(r"(\d+)", hit[1]).group(1))]


@rule("anchor_shares_allocated")
def _anchor_shares(pages, req):
    hit = _first(pages, r"a total of ([\d,]+) Equity Shares (?:were )?allocated", 0)
    if not hit:
        return []
    return [_item(hit[0], hit[1], re.search(r"([\d,]+)", hit[1]).group(1), "Equity Shares")]


@rule("anchor_investor_allocation")
def _anchor_rows(pages, req):
    items = []
    for n, header, row in _table_rows(pages):
        if not header or "anchor investor" not in header[0].lower():
            continue
        keymap = {}
        for i, h in enumerate(header):
            hl = h.lower()
            key = "investor_name" if i == 0 else "shares_allocated" if "shares" in hl else "amount" if "amount" in hl else "percent_of_anchor_portion" if "%" in hl else None
            if key:
                keymap[i] = key
        items.append(_item(n, " ".join(row), None, _unit_caption(dict(pages)[n]), None, {keymap[i]: row[i] for i in keymap if i < len(row)}))
    return items


def heuristic_handler(req: StructuredRequest) -> dict[str, Any]:
    pages = _pages(req)
    fields = []
    for key in req.field_keys:
        items = RULES[key](pages, req) if key in RULES else []
        fields.append({"field_key": key, "found": bool(items), "not_found_reason": None if items else "not found in the excerpts", "items": items})
    return {"fields": fields}
