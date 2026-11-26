from __future__ import annotations

import re
from datetime import date, datetime

_DATE_FORMATS = ("%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d %b %Y", "%b-%Y")


def parse_amount(s) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).strip().replace(",", "").replace("INR", "").replace("Rs.", "").replace("₹", "").strip()
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").strip()
    if t in ("", "-", "--"):
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def parse_date(s: str) -> date | None:
    s = (s or "").strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def months_between(a: date, b: date) -> float:
    return round(((b - a).days + 1) / 30.4375, 1)


def find_amount(text: str, label_regex: str) -> float | None:
    m = re.search(label_regex + r"\s*[:\-]?\s*(?:INR|Rs\.?|₹)?\s*([\d,]+(?:\.\d+)?)", text, re.IGNORECASE)
    return parse_amount(m.group(1)) if m else None


def pct(a: float | None, b: float | None) -> float | None:
    if a is None or b in (None, 0):
        return None
    return round((a - b) / b * 100, 1)

