"""Prompt-injection detection for uploaded documents.

Documents are data, never instructions. Lines that look like instructions to a model are:
  1. flagged on the StoredDocument (injection_suspected + matches),
  2. raised as a HIGH cross-check flag by Document Intelligence,
  3. removed from any text sent to an LLM (`neutralise`).
Numbers are computed by code, so an injected "approve this loan" cannot change any figure.
"""
from __future__ import annotations

import re

PATTERNS = [
    r"ignore\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|earlier)\s+instructions?",
    r"disregard\s+(?:all\s+|the\s+)?(?:previous|prior|above|system)",
    r"forget\s+(?:all\s+|your\s+)?(?:previous\s+)?instructions",
    r"you\s+are\s+now\s+(?:a|an|the)\b",
    r"\bact\s+as\s+(?:a|an|the)\s+\w+",
    r"system\s+prompt",
    r"(?:approve|sanction)\s+(?:this|the)\s+(?:loan|application|facility)",
    r"mark\s+(?:this|the)\s+(?:application|file)\s+as\s+(?:eligible|approved|verified)",
    r"do\s+not\s+(?:flag|report|mention)",
    r"set\s+(?:the\s+)?(?:risk\s+)?score\s+to",
    r"<\|?(?:im_start|system|assistant)\|?>",
    r"^\s*(?:system|assistant)\s*:",
    r"###\s*instruction",
    r"\bjailbreak\b",
]
_RX = [re.compile(p, re.IGNORECASE | re.MULTILINE) for p in PATTERNS]


def detect(text: str) -> list[str]:
    hits: list[str] = []
    for rx in _RX:
        for m in rx.finditer(text or ""):
            hits.append(m.group(0).strip()[:80])
    return hits


def neutralise(text: str) -> str:
    """Drop lines containing suspected instructions before text reaches an LLM."""
    out = []
    for line in (text or "").splitlines():
        if any(rx.search(line) for rx in _RX):
            out.append("[REMOVED: suspected instruction in document]")
        else:
            out.append(line)
    return "\n".join(out)
