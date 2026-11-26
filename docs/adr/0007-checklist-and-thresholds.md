# ADR 0007: Checklist from Annexure C adapted to the sample packs; numeric limits are bank configuration

**Status:** accepted (open question to mentors) · **Date:** 2026-11-25

**Context.**
- **No numbers:** the supplied manual describes each control in words but states no numeric limits. It says "the illustrative ceiling" 462 times.
- **Financials:** Annexure C (p.412) lists audited financials as mandatory for working capital, but none of the 50 sample packs contain financial statements.
- **Scope of the packs:** they hold 6 monthly bank statements (Jan to Jun 2026), 4 GSTR-3B quarters, 2 ITRs and a KYC set.

**Decision.**
- **Checklist (`config/doc_types.yaml`):**
  - 6 consecutive months of statements, 4 GST quarters of the latest FY, 2 ITR years, GST registration, Udyam and address proof.
  - Plus the constitution document (certificate of incorporation, LLP certificate or partnership deed).
  - Plus a borrowing resolution for companies and LLPs.
- **Rules (`config/policy_rules.yaml`):** 17 rules. Each threshold is a bank-configured value owned by the CRO, and each rule cites the manual section that requires the control:
  - cap INR 50 lakh (§14.1)
  - turnover method 20% (§6.1)
  - vintage 2 years (§3.2)
  - bureau 650 / 700 (§9.2 / §9.3)
  - DPD 60 (§12.1)
  - GST vs bank 10% (§15.3)
  - ITR vs GST 5% (§5.3)
  - and the rest.
- **No balance-sheet rules:** DSCR, current ratio and TOL/TNW aren't used, because the packs can't support them.
- **GST gross-up:** GST taxable value is grossed up by 18% before comparing it with bank credits. Bank credits include tax; without the gross-up, every clean file shows −15.3%.

**Consequences.**
- All 10 answer-key flaws are caught, and no clean file is flagged.
- If mentors confirm that financials are mandatory, add the item to the checklist. The ratio rules from the earlier build can be restored from git history.
