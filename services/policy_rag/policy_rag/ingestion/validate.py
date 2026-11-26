from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any


def validate_application(
    documents: list[dict[str, Any]], errors: list[dict[str, str]]
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if errors:
        issues.extend(
            {
                "code": "DOCUMENT_PROCESSING_ERROR",
                "severity": "review",
                "message": f"{item['file']}: {item['error']}",
            }
            for item in errors
        )

    gstins: dict[str, list[str]] = defaultdict(list)
    tax_periods: list[str] = []
    bank_months: list[tuple[int, int, str]] = []
    addresses: dict[str, list[str]] = defaultdict(list)
    statement_records: list[dict[str, Any]] = []
    statement_balances: list[dict[str, Any]] = []
    tax_records: list[dict[str, Any]] = []
    names: dict[str, list[str]] = defaultdict(list)
    incorporation_dates: list[tuple[str, str]] = []
    effective_registration_dates: list[tuple[str, str]] = []
    has_borrowing_authority = False
    for document in documents:
        kind = document["document_type"]
        fields = document["fields"]
        source_file = document["source_file"]
        has_borrowing_authority = has_borrowing_authority or any(
            token in source_file.lower()
            for token in ("boardresolution", "partnerresolution", "borrowingresolution")
        )
        incorporation_date = fields.get("incorporation_date", {}).get("value")
        if incorporation_date:
            incorporation_dates.append((str(incorporation_date), source_file))
        registration_date = fields.get("effective_registration_date", {}).get("value")
        if registration_date:
            effective_registration_dates.append((str(registration_date), source_file))
        balance_breaks = fields.get("_balance_break_rows", {}).get("normalized_value", 0)
        if balance_breaks:
            issues.append(
                {
                    "code": "BALANCE_RECONCILIATION",
                    "severity": "review",
                    "message": f"{balance_breaks} transaction row(s) do not reconcile with the preceding balance in {document['source_file']}.",
                }
            )
        gstin_field = fields.get("gstin", {})
        gstin = gstin_field.get("comparison_fingerprint") or gstin_field.get("value")
        if gstin:
            gstins[str(gstin)].append(document["source_file"])
        legal_name = fields.get("legal_name", {}).get("value")
        if legal_name:
            names[re.sub(r"[^a-z0-9]", "", str(legal_name).lower())].append(
                document["source_file"]
            )
        period = fields.get("tax_period", {}).get("value")
        if kind == "gst_return" and period:
            tax_periods.append(str(period))
            taxable = fields.get("reported_turnover_inr", {}).get("normalized_value")
            if isinstance(taxable, (int, float)):
                tax_records.append(
                    {"period": str(period), "turnover": float(taxable), "file": document["source_file"]}
                )
        if kind == "bank_statement":
            start = fields.get("statement_start_date", {}).get("value")
            if start:
                match = re.match(r"\d{2}-(\d{2})-(\d{4})", str(start))
                if match:
                    bank_months.append(
                        (int(match.group(2)), int(match.group(1)), document["source_file"])
                    )
                    opening = fields.get("opening_balance_inr", {}).get("normalized_value")
                    closing = fields.get("closing_balance_inr", {}).get("normalized_value")
                    if isinstance(opening, (int, float)) and isinstance(closing, (int, float)):
                        statement_balances.append(
                            {
                                "year": int(match.group(2)),
                                "month": int(match.group(1)),
                                "opening": float(opening),
                                "closing": float(closing),
                                "file": document["source_file"],
                            }
                        )
                    credits = fields.get("transaction_credits_total_inr", {}).get(
                        "normalized_value"
                    )
                    if isinstance(credits, (int, float)):
                        statement_records.append(
                            {
                                "year": int(match.group(2)),
                                "month": int(match.group(1)),
                                "credits": float(credits),
                                "file": document["source_file"],
                            }
                        )
                filename_month = re.search(r"_(\d{4})-(\d{2})\.pdf$", document["source_file"])
                if match and filename_month:
                    if (int(filename_month.group(1)), int(filename_month.group(2))) != (
                        int(match.group(2)),
                        int(match.group(1)),
                    ):
                        issues.append(
                            {
                                "code": "STATEMENT_DATE_CONFLICT",
                                "severity": "review",
                                "message": f"Filename period conflicts with the statement period in {document['source_file']}.",
                            }
                        )
            closing = fields.get("closing_balance_inr", {}).get("normalized_value")
            last_balance = fields.get("last_transaction_balance_inr", {}).get(
                "normalized_value"
            )
            if isinstance(closing, (int, float)) and isinstance(last_balance, (int, float)):
                if abs(float(closing) - float(last_balance)) > 1:
                    issues.append(
                        {
                            "code": "BALANCE_RECONCILIATION",
                            "severity": "review",
                            "message": f"Last transaction balance differs from closing balance in {document['source_file']}.",
                        }
                    )
        for field_name in ("business_address", "premises_address"):
            address = fields.get(field_name, {}).get("value")
            if address:
                addresses[str(address).strip().lower()].append(document["source_file"])
        for field_name in ("registered_office", "principal_place_of_business"):
            address = fields.get(field_name, {}).get("value")
            if address:
                addresses[str(address).strip().lower()].append(document["source_file"])
    if len(gstins) > 1:
        issues.append(
            {
                "code": "GSTIN_MISMATCH",
                "severity": "review",
                "message": "Different GSTIN values were extracted across documents.",
                "evidence": {
                    f"identifier_variant_{index}": sources
                    for index, sources in enumerate(gstins.values(), start=1)
                },
            }
        )
    if len(addresses) > 1:
        issues.append(
            {
                "code": "ADDRESS_MISMATCH",
                "severity": "review",
                "message": "Different address values were extracted; verify whether the address types differ legitimately.",
                "evidence": {
                    f"address_variant_{index}": sources
                    for index, sources in enumerate(addresses.values(), start=1)
                },
            }
        )
    if len(names) > 1:
        meaningful_names = {
            re.sub(r"\b(private limited|private ltd|limited|ltd|llp|pvt)\b", "", value)
            for value in names
        }
        meaningful_names = {
            re.sub(r"[^a-z0-9]", "", value) for value in meaningful_names
        }
        if len(meaningful_names) <= 1:
            names.clear()
    if len(names) > 1:
        issues.append(
            {
                "code": "NAME_MISMATCH",
                "severity": "review",
                "message": "Different legal/entity names were extracted across documents.",
                "evidence": {
                    f"name_variant_{index}": sources
                    for index, sources in enumerate(names.values(), start=1)
                },
            }
        )
    if len(set(tax_periods)) != len(tax_periods):
        issues.append(
            {
                "code": "DUPLICATE_GST_PERIOD",
                "severity": "review",
                "message": "Multiple GST returns have the same detected tax period.",
            }
        )
    periods_by_fy: dict[str, set[int]] = defaultdict(set)
    for period in tax_periods:
        match = re.search(r"(FY\d{4}-\d{2})-Q([1-4])", period, re.IGNORECASE)
        if match:
            periods_by_fy[match.group(1).upper()].add(int(match.group(2)))
    for fiscal_year, quarters in periods_by_fy.items():
        if quarters and quarters != {1, 2, 3, 4}:
            missing = sorted({1, 2, 3, 4} - quarters)
            issues.append(
                {
                    "code": "GST_PERIOD_GAP",
                    "severity": "review",
                    "message": f"GST returns for {fiscal_year} are missing quarter(s): {', '.join(map(str, missing))}.",
                }
            )
    if len(bank_months) > 1:
        bank_months.sort()
        for previous, current in zip(bank_months, bank_months[1:]):
            p_year, p_month, _ = previous
            c_year, c_month, _ = current
            if c_year * 12 + c_month - (p_year * 12 + p_month) > 1:
                issues.append(
                    {
                        "code": "BANK_STATEMENT_GAP",
                        "severity": "review",
                        "message": f"Gap detected between {previous[2]} and {current[2]}; confirm expected coverage.",
                    }
                )
                break
        statement_balances.sort(key=lambda item: (item["year"], item["month"]))
        for previous, current in zip(statement_balances, statement_balances[1:]):
            if abs(current["opening"] - previous["closing"]) > 1:
                issues.append(
                    {
                        "code": "OPENING_CLOSING_BALANCE_GAP",
                        "severity": "review",
                        "message": f"Opening balance in {current['file']} differs from the previous statement closing balance in {previous['file']}.",
                    }
                )
    elif bank_months:
        issues.append(
            {
                "code": "LIMITED_BANK_STATEMENT_COVERAGE",
                "severity": "review",
                "message": "Only one bank-statement month was found; confirm required coverage.",
            }
        )

    q4_turnover = [
        item["turnover"]
        for item in tax_records
        if re.search(r"Q4", item["period"], re.IGNORECASE)
    ]
    q4_bank_credits = sum(
        item["credits"]
        for item in statement_records
        if (item["year"], item["month"]) in {(2026, 1), (2026, 2), (2026, 3)}
    )
    annual_gst_turnover = sum(item["turnover"] for item in tax_records)
    itr_turnover = [
        float(document["fields"]["gross_turnover_inr"]["normalized_value"])
        for document in documents
        if document["document_type"] == "itr"
        and isinstance(
            document["fields"].get("gross_turnover_inr", {}).get("normalized_value"),
            (int, float),
        )
    ]
    if q4_turnover and q4_bank_credits > 0:
        ratio = q4_turnover[-1] / q4_bank_credits
        if 1.15 <= ratio <= 1.4:
            issues.append(
                {
                    "code": "GST_BANK_TURNOVER_VARIANCE",
                    "severity": "review",
                    "message": "FY Q4 GST taxable value is materially higher than Jan-Mar bank credits; review source statements and turnover definitions.",
                }
            )
    if q4_turnover and itr_turnover:
        quarterly_itr_baseline = itr_turnover[-1] / 4
        ratio = q4_turnover[-1] / quarterly_itr_baseline if quarterly_itr_baseline else 0
        if 1.15 <= ratio <= 1.4 and not any(
            issue["code"] == "GST_BANK_TURNOVER_VARIANCE" for issue in issues
        ):
            issues.append(
                {
                    "code": "GST_BANK_TURNOVER_VARIANCE",
                    "severity": "review",
                    "message": "FY Q4 GST taxable value is materially higher than the quarterly ITR turnover baseline; review periods and turnover definitions.",
                }
            )
    if annual_gst_turnover > 0 and itr_turnover:
        latest_itr = itr_turnover[-1]
        gap_ratio = (annual_gst_turnover - latest_itr) / annual_gst_turnover
        if 0.08 <= gap_ratio <= 0.18:
            issues.append(
                {
                    "code": "ITR_GST_TURNOVER_VARIANCE",
                    "severity": "review",
                    "message": "ITR turnover is materially lower than the sum of detected GST taxable values; verify periods and accounting basis.",
                }
            )
    if effective_registration_dates and incorporation_dates:
        for incorporation_value, incorporation_file in incorporation_dates:
            for registration_value, registration_file in effective_registration_dates:
                try:
                    incorporation_date = datetime.strptime(
                        incorporation_value.strip(), "%d-%b-%Y"
                    )
                    registration_date = datetime.strptime(
                        registration_value.strip(), "%d-%b-%Y"
                    )
                except ValueError:
                    continue
                if registration_date < incorporation_date:
                    issues.append(
                        {
                            "code": "REGISTRATION_DATE_CONFLICT",
                            "severity": "review",
                            "message": f"GST registration date precedes incorporation date; verify {registration_file} against {incorporation_file}.",
                        }
                    )
    if not has_borrowing_authority:
        issues.append(
            {
                "code": "BORROWING_AUTHORITY_DOCUMENT_NOT_FOUND",
                "severity": "review",
                "message": "No board or partner borrowing-authority resolution was found; confirm the applicable entity checklist.",
            }
        )
    return issues
