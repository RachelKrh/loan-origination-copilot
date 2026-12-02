from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from policy_rag.schemas.models import PageText


def _field(
    value: str | int | float,
    page: int,
    source_file: str,
    *,
    normalized_value: str | int | float | None = None,
    unit: str | None = None,
    confidence: float = 0.9,
) -> dict[str, Any]:
    return {
        "value": value,
        "normalized_value": normalized_value if normalized_value is not None else value,
        "unit": unit,
        "source_file": source_file,
        "page": page,
        "confidence": confidence,
        "status": "extracted",
        "method": "label_pattern",
    }


def _first_match(
    pages: list[PageText], pattern: str, source_file: str, flags: int = re.IGNORECASE
) -> dict[str, Any] | None:
    for page in pages:
        match = re.search(pattern, page.text, flags)
        if match:
            value = match.group(1).strip()
            value = re.split(
                r"\s+(?=(?:GSTIN|Constitution|Entity type|Effective date|State|"
                r"Assessment year|IFSC|Account number)\s*:)",
                value,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip()
            return _field(value, page.page_number, source_file)
    return None


def _money_value(raw: str) -> float | None:
    cleaned = raw.replace(",", "").replace("₹", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def _money_fields(pages: list[PageText], source_file: str) -> dict[str, dict[str, Any]]:
    labels = {
        "opening_balance_inr": r"Opening balance\s*\(INR\)\s*:\s*([\d,]+(?:\.\d+)?)",
        "closing_balance_inr": r"Closing balance\s*\(INR\)\s*:\s*([\d,]+(?:\.\d+)?)",
        "taxable_value_inr": r"Taxable value\s*\(INR\)\s*([\d,]+(?:\.\d+)?)",
        "taxable_value_row_inr": r"(?m)^Outward taxable supplies\s+([\d,]+(?:\.\d+)?)",
        "gross_turnover_inr": r"(?:Gross turnover\s*/\s*)?receipts from business(?: or profession)?\s*([\d,]+(?:\.\d+)?)",
        "net_profit_before_tax_inr": r"Net profit before tax\s*\(as per P&L\)\s*([\d,]+(?:\.\d+)?)",
        "total_income_inr": r"Total income\s*\(after adjustments\)\s*([\d,]+(?:\.\d+)?)",
        "tax_payable_inr": r"Tax payable(?:\s*\(approx\.\))?\s*([\d,]+(?:\.\d+)?)",
        "monthly_rent_inr": r"Monthly rent\s*\(INR\)\s*:\s*([\d,]+(?:\.\d+)?)",
    }
    found: dict[str, dict[str, Any]] = {}
    for field_name, pattern in labels.items():
        match = _first_match(pages, pattern, source_file)
        if match:
            numeric = _money_value(str(match["value"]))
            if numeric is not None:
                match["normalized_value"] = numeric
                match["unit"] = "INR"
                found[field_name] = match
    return found


def extract_document_fields(
    path: Path, document_type: str, pages: list[PageText]
) -> dict[str, dict[str, Any]]:
    source_file = path.name
    fields: dict[str, dict[str, Any]] = {}
    joined = "\n".join(page.text for page in pages)
    patterns = {
        "legal_name": r"(?:Account holder|Legal name|Assessee name|Name of taxpayer|Registered to|Name of enterprise)\s*:\s*([^\n]+)",
        "entity_name": r"Entity name\s*:\s*([^\n]+)",
        "gstin": r"GSTIN\s*:\s*([0-9A-Z]{15})",
        "tax_period": r"Tax period\s*:\s*([^\n]+)",
        "assessment_year": r"Assessment year\s*:\s*(AY[\d-]+)",
        "statement_period": r"Statement period\s*:\s*([^\n]+)",
        "entity_type": r"Constitution\s*:\s*([^\n]+)",
        "business_address": r"Business address\s*:\s*([^\n]+)",
        "premises_address": r"Premises\s*:\s*([^\n]+)",
        "registered_office": r"Registered office\s*:\s*([^\n]+)",
        "principal_place_of_business": r"Principal place of business\s*:\s*([^\n]+)",
        "ifsc": r"\bIFSC\s*:\s*([A-Z0-9]{11})\b",
        "registration_number": r"(?:Registration number|Certificate number|Registration No\.?)\s*:\s*([A-Z0-9/-]+)",
        "udyam_number": r"\b(UDYAM-[A-Z]{2}-\d{2}-\d{7})\b",
        "incorporation_date": r"Date of incorporation\s*/?\s*registration\s*:\s*([^\n]+)",
        "effective_registration_date": r"Effective date of registration\s*:\s*([^\n]+)",
    }
    for field_name, pattern in patterns.items():
        match = _first_match(pages, pattern, source_file)
        if match:
            fields[field_name] = match

    account_match = _first_match(
        pages, r"Account number\s*:\s*([0-9Xx* -]{6,})", source_file
    )
    if account_match:
        digits = re.sub(r"\D", "", str(account_match["value"]))
        account_match["value"] = f"****{digits[-4:]}" if digits else "****"
        account_match["normalized_value"] = account_match["value"]
        account_match["method"] = "masked_pattern"
        fields["masked_account_number"] = account_match

    fields.update(_money_fields(pages, source_file))

    if document_type == "bank_statement":
        statement_period = fields.get("statement_period")
        if statement_period:
            match = re.search(
                r"(\d{2}-\d{2}-\d{4})\s+to\s+(\d{2}-\d{2}-\d{4})",
                str(statement_period["value"]),
                re.IGNORECASE,
            )
            if match:
                fields["statement_start_date"] = _field(
                    match.group(1), statement_period["page"], source_file
                )
                fields["statement_end_date"] = _field(
                    match.group(2), statement_period["page"], source_file
                )
        credits: list[float] = []
        debits: list[float] = []
        opening = fields.get("opening_balance_inr", {}).get("normalized_value")
        previous_balance = float(opening) if isinstance(opening, (int, float)) else None
        for page in pages:
            rows: list[list[str]] = []
            current_row: list[str] | None = None
            for line in page.text.splitlines():
                if re.match(r"^\d{2}-[A-Za-z]{3}-\d{4}\s*$", line.strip()):
                    if current_row:
                        rows.append(current_row)
                    current_row = [line.strip()]
                elif current_row is not None:
                    current_row.append(line.strip())
            if current_row:
                rows.append(current_row)
            for row in rows:
                amounts = [
                    parsed
                    for line in row[1:]
                    if (parsed := _money_value(line)) is not None
                ]
                if not amounts:
                    continue
                current_balance = amounts[-1]
                if previous_balance is not None:
                    movement = current_balance - previous_balance
                    transaction_amount = sum(amounts[:-1])
                    if (
                        transaction_amount > 0
                        and abs(abs(movement) - transaction_amount) > 1
                    ):
                        fields.setdefault("_balance_break_rows", _field(
                            0, page.page_number, source_file, confidence=1.0
                        ))
                        fields["_balance_break_rows"]["normalized_value"] += 1
                    if movement > 0:
                        credits.append(movement)
                    elif movement < 0:
                        debits.append(abs(movement))
                previous_balance = current_balance
        if credits:
            fields["transaction_credits_total_inr"] = _field(
                sum(credits), pages[0].page_number, source_file, unit="INR"
            )
        if debits:
            fields["transaction_debits_total_inr"] = _field(
                sum(debits), pages[0].page_number, source_file, unit="INR"
            )
        if previous_balance is not None:
            fields["last_transaction_balance_inr"] = _field(
                previous_balance, pages[-1].page_number, source_file, unit="INR"
            )
    if document_type == "gst_return" and "taxable_value_inr" in fields:
        fields["reported_turnover_inr"] = fields["taxable_value_inr"]
    if document_type == "gst_return" and "taxable_value_row_inr" in fields:
        fields["reported_turnover_inr"] = fields["taxable_value_row_inr"]
    if document_type == "itr" and "gross_turnover_inr" in fields:
        fields["reported_turnover_inr"] = fields["gross_turnover_inr"]

    if "legal_name" not in fields and "entity_name" in fields:
        fields["legal_name"] = fields["entity_name"]
    if "legal_name" not in fields:
        name = path.parent.parent.name if path.parent.name.lower() == "documents" else path.parent.name
        if document_type != "unknown" and name:
            fields["company_folder_name"] = _field(
                name.replace("_", " "), 1, source_file, confidence=0.5
            )
    return fields
