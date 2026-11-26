from __future__ import annotations

from pathlib import Path


def classify_document(path: Path, text: str) -> str:
    name = path.name.lower()
    content = text[:6000].lower()
    if "bankstatement" in name or "account statement" in content:
        return "bank_statement"
    if "_kyc_" in name or any(
        token in content
        for token in ("udyam registration", "certificate of incorporation", "gst registration certificate")
    ):
        return "kyc"
    if "gstreturn" in name or "gstr-3b" in content or "gstin:" in content:
        return "gst_return"
    if "_itr_" in name or "income tax return" in content or "assessment year" in content:
        return "itr"
    return "unknown"
