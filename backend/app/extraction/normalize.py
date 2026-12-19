"""Deterministic normalisation: numbers, units, dates, periods.

The model only reports what the page prints. Everything here is plain code, so a unit conversion or a date
parse can be audited and unit-tested. Nothing here guesses: if the page does not state a unit, a period or
a currency, the normalised value is left empty and the candidate is flagged for review.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from dateutil import parser as dateparser

from app.extraction.registry import FieldSpec, RecordField

# ---- numbers -------------------------------------------------------------------------------------------
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?|\.\d+")
_PLACEHOLDER = re.compile(r"^\s*(?:\[?\s*[●•*]+\s*\]?|[-–—]+|n/?a|n\.a\.?|nil|not (?:available|applicable))\s*$", re.I)
_NEGATIVE = re.compile(r"^\s*(?:\(.*\)|[-−–—]\s*[\d₹]|\(?\s*[-−–]\s*[\d₹])")


def is_placeholder(raw: str | None) -> bool:
    """[●], blank, dashes: a placeholder is the absence of a value, not a value."""
    return raw is None or not raw.strip() or bool(_PLACEHOLDER.match(raw))


def parse_number(raw: str) -> Decimal | None:
    """Parse exactly one number from text such as '₹ 1,23,456.70', '(45.6)', '10.5%'. Else None."""
    if is_placeholder(raw):
        return None
    found = _NUMBER.findall(raw)
    if len(found) != 1:  # a range, a list or no digits at all: do not pick one
        return None
    try:
        value = Decimal(found[0].replace(",", ""))
    except InvalidOperation:
        return None
    return -value if _NEGATIVE.match(raw) else value


# ---- units ---------------------------------------------------------------------------------------------
# Conversion factors into INR crore (1 crore = 10 million = 100 lakh).
SCALE_TO_CRORE: dict[str, Decimal] = {
    "crore": Decimal(1), "crores": Decimal(1), "cr": Decimal(1),
    "lakh": Decimal("0.01"), "lakhs": Decimal("0.01"), "lac": Decimal("0.01"), "lacs": Decimal("0.01"),
    "million": Decimal("0.1"), "millions": Decimal("0.1"), "mn": Decimal("0.1"),
    "billion": Decimal(100), "billions": Decimal(100), "bn": Decimal(100),
    "thousand": Decimal("0.0001"), "thousands": Decimal("0.0001"),
}  # fmt: skip
_SCALE_RE = re.compile(r"(?<![a-z])(" + "|".join(sorted(SCALE_TO_CRORE, key=len, reverse=True)) + r")(?![a-z])", re.I)
_CURRENCY_RE = re.compile(r"₹|\brs\b\.?|\binr\b|\brupees?\b", re.I)


def detect_scale(*texts: str | None) -> str | None:
    """The first scale word found in the given texts (stated unit first), or None."""
    for text in texts:
        if text and (m := _SCALE_RE.search(text)):
            return m.group(1).lower()
    return None


def detect_currency(*texts: str | None) -> str | None:
    return "INR" if any(t and _CURRENCY_RE.search(t) for t in texts) else None


def unit_supported(stated_unit: str | None, page_text: str) -> bool:
    """A stated unit is trusted only if its scale word or currency actually appears on the cited page."""
    if not stated_unit:
        return False
    scale, currency = detect_scale(stated_unit), detect_currency(stated_unit)
    if scale and not re.search(rf"(?<![a-z]){re.escape(scale)}(?![a-z])", page_text, re.I):
        return False
    if currency and not _CURRENCY_RE.search(page_text):
        return False
    return bool(scale or currency or "%" in stated_unit)


# ---- dates ---------------------------------------------------------------------------------------------
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DATE_HINT = re.compile(
    rf"\d{{1,2}}[\-/.]\d{{1,2}}[\-/.]\d{{2,4}}"  # 15/10/2026
    rf"|\d{{1,2}}(?:st|nd|rd|th)?[\s\-/.,]*{_MONTH}[\s\-/.,]*\d{{2,4}}"  # 15-Oct-2026, 15 October 2026
    rf"|{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}",  # October 15, 2026
    re.I,
)


def parse_date(raw: str) -> date | None:
    """Parse a printed date (dd-mm-yyyy first, as Indian documents print). Verifies day and year are in the text."""
    m = _DATE_HINT.search(raw or "")
    if not m:
        return None
    try:
        d = dateparser.parse(m.group(0), dayfirst=True, fuzzy=False).date()
    except (ValueError, OverflowError):
        return None
    if not 2000 <= d.year <= 2100:
        return None
    nums = re.findall(r"\d+", m.group(0))
    return d if str(d.year) in nums or str(d.year % 100).zfill(2) in nums else None


def find_date_text(text: str) -> str | None:
    """The printed date inside a longer string, exactly as written."""
    m = _DATE_HINT.search(text or "")
    return m.group(0) if m and parse_date(m.group(0)) else None


# ---- periods -------------------------------------------------------------------------------------------
_COUNT = {"one": 1, "two": 2, "three": 3, "four": 4, "six": 6, "nine": 9, "twelve": 12}


def normalize_period(raw: str | None) -> str | None:
    """FY2025 for fiscal years, '3M_ENDED_2026-06-30' for interim periods, else None (left for review)."""
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    m = re.search(r"(?:fiscal(?:\s+year)?|financial\s+year|f\.?\s?y\.?)\s*[-:]?\s*(20\d\d)(?:\s*[-–/]\s*(\d{2,4}))?", text, re.I)
    if m:
        year = int(m.group(1))
        end = m.group(2)
        if end:  # FY 2024-25 means the year ending March 2025
            year = int(end) if len(end) == 4 else (year // 100) * 100 + int(end)
        return f"FY{year}"
    m = re.fullmatch(r"\s*(20\d\d)\s*[-–/]\s*(\d{2,4})\s*", text)
    if m:
        end = m.group(2)
        return f"FY{int(end) if len(end) == 4 else int(m.group(1)[:2] + end)}"
    d = parse_date(text)
    if d:
        m = re.search(r"(\w+)\s+months?\s+(?:period\s+)?ended", text, re.I)
        months = _COUNT.get(m.group(1).lower()) if m else None
        if m and months is None and m.group(1).isdigit():
            months = int(m.group(1))
        if months:
            return f"{months}M_ENDED_{d.isoformat()}"
        if re.search(r"(?:year|fiscal)\s+ended", text, re.I):
            return f"FY{d.year}" if d.month == 3 else f"12M_ENDED_{d.isoformat()}"
    return None


# ---- IPO type ------------------------------------------------------------------------------------------
def classify_ipo_type(raw: str) -> str | None:
    text = raw.lower()
    tags = []
    if "book" in text and "built" in text:
        tags.append("book_built")
    if "fixed price" in text:
        tags.append("fixed_price")
    if "fresh issue" in text or "fresh" in text:
        tags.append("fresh_issue")
    if "offer for sale" in text or "ofs" in text:
        tags.append("offer_for_sale")
    return "|".join(tags) or None


# ---- one value -----------------------------------------------------------------------------------------
@dataclass
class Normalized:
    value_type: str
    normalized_value: str | None = None
    numeric: Decimal | None = None
    unit: str | None = None
    currency: str | None = None
    issues: list[str] = field(default_factory=list)  # parse_failed, unit_unclear, currency_not_stated, out_of_range, ...

    @property
    def hard_failure(self) -> bool:
        return any(i in ("parse_failed", "out_of_range", "not_whole_number", "negative_not_allowed", "placeholder") for i in self.issues)


def _plain(d: Decimal) -> str:
    return format(d.normalize(), "f") if d == d.to_integral() or d.as_tuple().exponent < 0 else format(d, "f")


def normalize_value(
    spec: FieldSpec | RecordField, raw: str | None, stated_unit: str | None = None, evidence: str = "", page_text: str = ""
) -> Normalized:
    """Normalise one printed value. `evidence` is the quote it came from; the unit may be read from it."""
    out = Normalized(value_type=spec.type)
    if raw is None or is_placeholder(raw):
        out.issues.append("placeholder")
        return out
    t = spec.type
    if t == "text":
        out.normalized_value = re.sub(r"\s+", " ", raw).strip()
        return out
    if t == "enum_text":
        out.normalized_value = classify_ipo_type(raw)
        out.unit = "text"
        if out.normalized_value is None:
            out.issues.append("unclassified")
        return out
    if t == "date":
        d = parse_date(raw)
        if d is None:
            out.issues.append("parse_failed")
        else:
            out.normalized_value, out.unit = d.isoformat(), "date"
        return out

    number = parse_number(raw)
    if number is None:
        out.issues.append("parse_failed")
        return out
    if number < 0 and not spec.allow_negative:
        out.issues.append("negative_not_allowed")
        return out
    unit = spec.canonical_unit

    if t == "integer":
        if number != number.to_integral():
            out.issues.append("not_whole_number")
            return out
        out.numeric, out.unit = number, unit
    elif t == "percent":
        if not Decimal(-100) <= number <= Decimal(100):
            out.issues.append("out_of_range")
            return out
        out.numeric, out.unit = number, "percent"
    elif t == "decimal":
        out.numeric, out.unit = number, unit
    elif t == "money":
        out.currency = detect_currency(stated_unit, evidence, raw)
        if unit == "inr_crore":
            usable = stated_unit if unit_supported(stated_unit, page_text) else None
            scale = detect_scale(usable, evidence)  # the stated unit, else a scale word inside the quote itself
            if scale is None:
                out.issues.append("unit_unclear")  # never assume million or crore
                out.numeric = None
            else:
                out.numeric = number * SCALE_TO_CRORE[scale]
                out.unit = "INR crore"
                if stated_unit and usable is None and detect_scale(stated_unit) and detect_scale(stated_unit) != scale:
                    out.issues.append("unit_unverified")
        else:  # inr_per_share
            out.numeric, out.unit = number, "INR per share"
            if out.currency is None:
                out.issues.append("currency_not_stated")
    out.normalized_value = _plain(out.numeric) if out.numeric is not None else None
    return out
