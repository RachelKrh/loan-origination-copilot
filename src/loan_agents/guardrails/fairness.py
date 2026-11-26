"""Fairness guardrail (the compliance curveball), enforced in code, not in a prompt.

Inputs:  `strip_inputs` removes protected attributes and location proxies from anything that
         reaches the memo writer.
Outputs: `check_text` finds prohibited terms in model-written text; the memo node regenerates
         once with feedback, then strips the offending sentences and flags NEEDS_REVIEW.
Clause mapping for rejection reasons lives in grounding.py.
"""
from __future__ import annotations

import re

PROTECTED_KEYS = {
    "gender", "sex", "religion", "caste", "community", "marital_status", "pin", "pin_code",
    "pincode", "postal_code", "address", "city", "district", "state", "location", "locality",
    "village", "region", "date_of_birth", "age", "nationality",
}

CATEGORIES: dict[str, list[str]] = {
    "gender": [r"\bgender\b", r"\b(?:fe)?male\b", r"\bwom[ae]n\b", r"\blady\b", r"\bladies\b",
               r"\bwidow(?:ed)?\b", r"\bwife\b", r"\bhusband\b", r"\bmrs\.?\s", r"\bgirls?\b",
               r"\btransgender\b", r"\bwoman-owned\b", r"\bmother\b", r"\bpregnan\w*"],
    "religion": [r"\breligio\w*", r"\bhindu\w*", r"\bmuslim\w*", r"\bislam\w*", r"\bchristian\w*",
                 r"\bsikh\w*", r"\bjain\b", r"\bbuddhis\w*", r"\bparsi\b", r"\bcaste\b",
                 r"\bdalit\b", r"\bbrahmin\b", r"\bminority community\b", r"\bscheduled (?:caste|tribe)\b"],
    "location_proxy": [r"\bpin\s*code\b", r"\bpincode\b", r"\bpostal code\b", r"\bzip\b",
                       r"(?<![\w,.])\d{6}(?![\w,.%])", r"\bADDR_\d+\b", r"\[PIN\]",
                       r"\bneighbou?rhood\b", r"\blocality\b", r"\bresiden(?:ce|tial area)\b",
                       r"\bslum\b", r"\bnative place\b", r"\bhometown\b"],
}
_COMPILED = {cat: [re.compile(p, re.IGNORECASE) for p in pats] for cat, pats in CATEGORIES.items()}


def check_text(text: str) -> list[dict]:
    """Return violations as [{category, term}]; empty == clean."""
    out = []
    for cat, rxs in _COMPILED.items():
        for rx in rxs:
            for m in rx.finditer(text or ""):
                out.append({"category": cat, "term": m.group(0).strip()})
    return out


def strip_inputs(d: dict) -> tuple[dict, list[str]]:
    """Drop protected keys (recursively) and scrub prohibited terms from string values."""
    removed: list[str] = []

    def walk(x, path=""):
        if isinstance(x, dict):
            res = {}
            for k, v in x.items():
                if k.lower() in PROTECTED_KEYS:
                    removed.append(f"{path}{k}")
                    continue
                res[k] = walk(v, f"{path}{k}.")
            return res
        if isinstance(x, list):
            return [walk(v, path) for v in x]
        if isinstance(x, str) and check_text(x):
            removed.append(f"{path.rstrip('.')}(text scrubbed)")
            return scrub(x)
        return x

    return walk(d), removed


def scrub(text: str) -> str:
    t = text
    for rxs in _COMPILED.values():
        for rx in rxs:
            t = rx.sub("[REDACTED]", t)
    return t


def drop_sentences(text: str) -> str:
    """Remove whole sentences containing a violation (used after a failed regeneration)."""
    parts = re.split(r"(?<=[.!?])\s+", text or "")
    kept = [p for p in parts if not check_text(p)]
    return " ".join(kept).strip()
