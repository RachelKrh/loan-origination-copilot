# Demo runbook (6 minutes + backup)

Covers CLAUDE.md §12:
- a happy path
- an exception path (missing documents)
- a human-approval step
- a handled failure
- the compliance curveball

Everything runs live against the mock bank APIs and the policy RAG. Nothing is hard-coded.

## Applications used

| App | Business | What it shows | Expected |
|---|---|---|---|
| LN-2026-0018 | Kavery Enterprises (partnership) | Happy path, 17 documents, all 17 rules pass | ELIGIBLE, score about 867 Low |
| LN-2026-0024 | Malabar Traders LLP | March 2026 bank statement missing (answer key #2) | Stops at intake, applicant request; round 2 re-upload makes it ELIGIBLE |
| LN-2026-0004 | Brahmaputra Metal Works | GST taxable value overstated by 25% (answer key #7) | REFER on R-GST-01 (§15.3) and R-GST-02 (§5.3) |
| LN-2026-0045 | Thar Jewellers | Requested INR 65 lakh, above the INR 50 lakh cap (planted) | REJECT, reason R-AMT-01 (§14.1) |
| LN-2026-0030 | Nilgiri Tea Exports LLP | Clean file, used for the scorecard outage drill | Score UNAVAILABLE, then retried |

Other planted cases:
- **Lonavala (0022):** bureau score 642 and 95 days past due, so REJECT.
- **Ravi Bakery (0037):** bureau score 684, so REFER.
- **Doon Hardware (0009):** KYC re-verification due, so REFER.

The rest of the answer-key flaws, each a REFER:
- Konark (0019): GSTIN mismatch
- Kosi (0020): name mismatch
- Ellora (0010): balance break
- Sahyadri (0039): ITR vs GST gap
- Jhelum (0017): registration date conflict

And:
- **Bhadra (0003) and Ozone (0031):** missing documents, each with a prepared re-upload.
- **Cauvery (0005):** no KYC pack at all.

Logins (password `demo123` for all): `uw-01` underwriter, `analyst-01` analyst (can't decide), `compliance-01` (read-only, masked text only).

## 15 minutes before

```bash
make demo-reset            # = docker compose down -v && up -d : clean copilot.db, mocks reseeded, no faults
open http://localhost:8100
```
Keep a terminal open for the fault drill (step 4), or use `:8000/docs` → `PUT /admin/faults/{service}`.
- **Optional:** sign in as `uw-01` and click **Run copilot on all new applications** to fill the queue. It takes about 40 s offline. Then reset again, so the live runs happen in front of the panel.
- **Rehearsal:** `make test` and `make eval`. The eval prints the metrics table used in the evaluation report.

## Script

### 1. Happy path: LN-2026-0018 (about 1.5 min)
1. **Work queue:** 50 applications sorted by SLA clock, with Copilot status, completeness and risk band. *"These are the 50 supplied sample dossiers; the LOS, bureau, core banking and scorecard are the team's mock services."*
2. Open **LN-2026-0018**, then **Run copilot**. The pipeline stepper ticks through Intake → Documents → Policy → Risk → Memo in about a second.
3. **Credit memo draft:** every sentence carries evidence chips (bank statements, GST, bureau) and policy chips. Click a chip such as **Policy §6.1** to open the clause text from the manual. *"Drafted from verified facts only; the recommendation is the rules engine's, not the model's."*
4. **Documents:**
   - The checklist (Annexure C, adapted to the sample packs) shows 17 uploaded files, how each was classified (method: rules) and what PII was masked.
   - Click **Original** on a bank statement to see the real PDF (this view is audited), then **Masked text** to see `PERSON_1` and `XXXX4461`. *"Only the masked text is stored or sent to a model."*
5. **Risk score:** 867 / Low, scorecard v3.2, with reason codes. Read-only: *"the copilot cannot create or change the score."*
6. **Agent trace:** one panel per stage. Open *1 · Intake agent* to show the classification table, then *3 · Policy agent* for the 17 rules with the clause, page and quoted sentence.
7. **Decision card:** enter a rationale, then **Approve**. The card shows *Recorded in the LOS* and the approval token `APR-…`, read back from the LOS.
8. **Audit trail** tab: every step, with actor, model, prompt version and rules version. The underwriter's decision is a *human* row.

### 2. Exception path: LN-2026-0024, missing statement (about 1.5 min)
1. Open **LN-2026-0024**, then **Run copilot**.
   - It stops with *Cannot proceed: 1 required document is missing*. The Documents tab says *3 consecutive months (2026-01, 2026-02, 2026-04 …); 6 required*.
   - The Risk tab is empty. *"An incomplete file is never scored. The scorecard API was not called."*
2. **Credit memo draft** tab: the drafted request to the applicant asks for documents only, never a decision. Click **Edit draft**, then **Hand to relationship manager**. *"The copilot never contacts the applicant itself."*
3. Status strip: click **Use the prepared demo re-upload** (the March statement), or upload any PDF. Round 2 runs, the checklist is complete, and the result is ELIGIBLE.
4. **Agent trace:** both rounds are listed, intake round 1 with the gap and intake round 2 complete.

### 3. Policy deviations and the human gate: LN-2026-0004 and LN-2026-0045 (about 1.5 min)
1. **LN-2026-0004:** run it and open **Policy findings**.
   - Two deviations come first, with red and amber bars: GST vs bank credits +25% against a 10% limit, and ITR vs GST −5.8%.
   - Each shows its clause (§15.3, §5.3) with the quoted policy sentence highlighted.
   - *"The manual gives no numbers ('the illustrative ceiling'). The limits are bank-configured values; the citation shows which control requires the check."*
2. **LN-2026-0045:** run it, then **Reject…**.
   - Tick **Business vintage of at least 2 years…** (R-VIN-01, §3.2), which is listed under *Other approved reasons*, then **Confirm rejection**. It's blocked: *"Decision blocked by the human gate: rejection reason(s) ['R-VIN-01'] are not supported by this case's findings"*.
   - Now tick **R-AMT-01** (supported by this case, §14.1) and confirm. It's written to the LOS, and the LOS record carries the clause-mapped reason.
3. Optional: sign in as `analyst-01`. The decision card says *Only an underwriter can decide*, and the API returns 403. Sign in as `compliance-01`: no Original button, masked text only.

### 4. Handled failure: scorecard timeout (about 1 min)
1. Terminal:
   ```bash
   curl -X PUT -H "X-API-Key: dev-key" -H "Content-Type: application/json" \
     -d '{"mode":"timeout","delay_ms":8000}' http://localhost:8000/admin/faults/scorecard
   ```
2. Open **LN-2026-0030**, then **Run copilot**. After about 15 s (3 attempts of 5 s within a 20 s deadline):
   - The stepper shows **Risk: failed**, the Risk tab says *score has not returned*, and the memo says the score is unavailable.
   - Quality & trust shows an active alert for `risk_scorecard`.
   - *"No score is estimated. The LLM never invents one."*
3. Clear the fault: `curl -X DELETE -H "X-API-Key: dev-key" http://localhost:8000/admin/faults`. Click **Retry risk score**: the score is 841 and memo v2.
4. Variant (LOS outage): set `.../admin/faults/los` to `{"mode":"error","status_code":503}`, then Approve. The card shows *Not yet recorded*. Clear the fault, then **Retry LOS update**; the idempotency key prevents a double write.

### 5. Compliance curveball (about 30 s)
```bash
docker compose exec copilot loan curveball LN-2026-0045
```
- `a_input_proxy`: "women-run Hindu family business near PIN code 560038" is stripped before memo generation.
- `b_memo_cites_pin`: a draft citing a PIN code and gender is blocked and regenerated. The persistent variant is sanitised and marked NEEDS_REVIEW.
- `c_rejection_without_clause`: a reason citing a non-existent clause 99.9 is removed from the memo and blocked at the gate, and an unverified hard reject can't produce REJECT.

All four print `PASS`. The scorecard also refuses `pin_code` and `gender` as inputs (`:8000/docs` → `POST /scorecard/score`).

## If a mentor changes an input live
- **Bureau score:** in `services/mock_services/app/seed.json`, set a customer's `bureau_score` to 640, then `docker compose up -d --build` (or `make dev`). Run that application: R-BUR-01 fails and the result is REJECT.
- **Requested amount:** change `requested_amount` in the same file. Above 50 lakh gives R-AMT-01 REJECT; above 20% of turnover gives R-LIM-01 REFER.
- **Own document:** on any case waiting for documents, upload a PDF. It goes through the same masking, extraction, checks and rules.
- **Any fault:** `latency`, `error` (any status) or `timeout`, on `los`, `bureau`, `core_banking` or `scorecard`.

## Backup: CLI only (also the script for the 5-minute video)
```bash
docker compose exec copilot sh -c '
loan run LN-2026-0018 && loan decide LN-2026-0018 --decision APPROVE --user uw-01 --password demo123 --justification "Clean file"
loan run LN-2026-0024 && loan show LN-2026-0024 --request && loan upload LN-2026-0024
loan run LN-2026-0045 && loan decide LN-2026-0045 --decision REJECT --reason R-VIN-01 --user uw-01 --password demo123   # blocked
loan decide LN-2026-0045 --decision REJECT --reason R-AMT-01 --user uw-01 --password demo123 --justification "Above cap"
loan fault scorecard 503 && loan run LN-2026-0030 && loan fault scorecard clear
loan decide LN-2026-0030 --decision RETRY_SCORE --user uw-01 --password demo123
loan check-policy && loan curveball LN-2026-0045 && loan trace LN-2026-0018 --stage intake'
```
The CLI and the workbench share the engine state inside the container. Refresh the browser to see CLI runs.

## Likely panel questions
- **"Where does the LLM touch numbers?"** Nowhere.
  - Figures come from `extraction/dossier.py` (R3's extractor plus our metric code).
  - Eligibility comes from `tools/rules.py`, and the score from the scorecard API.
  - The memo guard rejects any number that isn't in a fact.
- **"Can the gate be skipped?"** No.
  - The only edge into `action` is from `human_gate`.
  - The gate validates the role and clauses and issues the approval token.
  - The LOS refuses a write without the token, and the decision API needs an underwriter session.
- **"Why does the clause text read oddly?"** The supplied manual is a synthetic training edition with generated wording and no numeric limits. The system quotes it verbatim and verifies the quote is really in that section.
- **"What does the external model see?"** Masked facts only. `llm.structured` refuses a prompt that contains raw PII, and every prompt is captured for the PII scan.
- **"Without Azure keys, is this real?"** Yes, except the wording. The workflow, rules, RAG retrieval, scorecard and LOS calls are all real. The memo writer is labelled `offline-template` in the memo banner and the audit trail.
