# Mock enterprise services

Synthetic stand-ins for the systems the SME Loan Origination Copilot talks to through its adapter layer. One FastAPI app, four services. Bank data (customers, applications, decisions) is in in-memory SQLite rebuilt from `app/seed.json` on every start. The scorecard is stateless and driven by `app/scorecard_rules.json`.

| Service | Prefix | What it mocks |
|---|---|---|
| Loan Origination System (LOS) | `/los` | Applications, stage updates, writing the underwriter's decision |
| Credit bureau | `/bureau` | Bureau score and history by customer |
| Core banking | `/core-banking` | Accounts, balances, relationship age, KYC status |
| Risk scorecard | `/scorecard` | Risk score, band and reason codes from values sent in the request |

## Run

```bash
cd mock_services
```

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate.bat
```

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

```bash
uvicorn app.main:app --port 8000
```

Interactive docs are at http://localhost:8000/docs. Run the tests with `python -m pytest -q`. A Dockerfile is included (`docker build -t mock-services .`).

Every call except `/health` needs the header `X-API-Key` (default `dev-key`, set `MOCK_API_KEY` to change it).

## Endpoints

**LOS**

| Method and path | Purpose |
|---|---|
| `GET /los/applications?stage=&limit=` | List applications |
| `GET /los/applications/{app_id}` | One application |
| `POST /los/applications` | Create (`customer_id`, `business_name`, `requested_amount` up to 50 lakh) |
| `PATCH /los/applications/{app_id}/stage` | Move the application through copilot stages |
| `POST /los/applications/{app_id}/decision` | Record the decision (see rules below) |
| `GET /los/applications/{app_id}/decision` | Read it back |

**Bureau:** `GET /bureau/scores/{customer_id}`

**Core banking:** `GET /core-banking/customers/{customer_id}/accounts` and `GET /core-banking/customers/{customer_id}/kyc`

**Scorecard:** `POST /scorecard/score` and `GET /scorecard/model` (see below)

**Test controls:** `POST /admin/reset`, `POST /admin/scorecard/reload`, `GET /admin/faults`, `PUT /admin/faults/{service}`, `DELETE /admin/faults`

## Decision rules (mock, mirror the real controls)

- `Idempotency-Key` header is required. Replaying the same key with the same body returns the stored response (HTTP 200, header `Idempotent-Replay: true`). The same key with a different body is rejected (422).
- `approval_token` must start with `APR-` and be at least 12 characters. Without it the LOS returns 403. This stands in for the human-gate approval token the Action agent must carry.
- `rationale` is required. A rejection needs at least one `reason_codes` entry.
- One decision per application. A second one returns 409.
- `approved_amount` cannot exceed the requested amount and defaults to it.
- `sent_back` returns the application to stage `intake` with status `sent_back`. `approved` and `rejected` set stage `decided`.

## Risk scorecard

`POST /scorecard/score` returns a score from 300 to 900 (higher = lower risk), a band, up to three reason codes and the points each rule added or took. The LLM never creates or changes the score.

The service reads no database and no Chroma. The extracted and calculated values are sent in the request body:

```json
{
  "app_id": "LN-2026-0412",
  "customer_id": "CUST-0412",
  "features": {
    "bureau_score": 712, "business_vintage_years": 6, "cheque_returns_12m": 3,
    "turnover_variance_pct": 13.8, "avg_balance_12m": 620000, "requested_amount": 3200000,
    "annual_bank_credits": 33100000, "max_gst_filing_delay_days": 41
  }
}
```

That request (saved as `samples/score_request_0412.json`) returns 648, Medium, with reasons for cheque returns, turnover mismatch and late GST. From Command Prompt:

```bash
curl -X POST -H "X-API-Key: dev-key" -H "Content-Type: application/json" -d @samples/score_request_0412.json http://localhost:8000/scorecard/score
```

| Feature | Comes from |
|---|---|
| `cheque_returns_12m`, `avg_balance_12m`, `annual_bank_credits` | Bank statements, calculated in code |
| `turnover_variance_pct`, `max_gst_filing_delay_days` | GST returns against bank credits, calculated in code |
| `requested_amount` | The loan application |
| `business_vintage_years` | Core banking |
| `bureau_score` | Credit bureau |

Validation: a missing field, an unknown field, a wrong type or an out-of-range value returns 422 with a list of `{field, error}`. Protected attributes and proxy fields (gender, religion, PIN code, locality and others in `forbidden_fields`) are rejected by name.

### Changing the rules

All numbers are in `app/scorecard_rules.json`: base score, score limits, bands, each rule's pivot, slope and caps, reason codes and wording, input ranges and the forbidden-field list. Each rule is `points = (value limited to input_min..input_max, minus pivot) x slope`, then limited to min_points..max_points.

Edit the file, then call `POST /admin/scorecard/reload` to apply it without a restart. A file with errors is rejected with a message and the previous rules stay active. A bad file at startup stops the service with the same message. Use `SCORECARD_RULES_PATH` to point to another file. `GET /scorecard/model` shows the active rules.

Still in code: the two derived features (`balance_to_request_ratio`, `exposure_pct`) and the list of input names the engine understands. A brand-new input needs a code change.

The values in the file are placeholders for the demo. The real scorecard belongs to the Chief Risk Officer.

## Failure injection (for the demo's failure drill)

Per request, with a header:

```bash
curl -H "X-API-Key: dev-key" -H "X-Mock-Fault: error:503" http://localhost:8000/bureau/scores/CUST-0412
```

Header values: `latency:<ms>`, `error:<status>`, `timeout[:<ms>]` (returns 504 after the delay).

Sticky, for the next N requests to one service (`los`, `bureau`, `core_banking` or `scorecard`):

```bash
curl -X PUT -H "X-API-Key: dev-key" -H "Content-Type: application/json" -d '{"mode":"latency","delay_ms":2500,"remaining":5}' http://localhost:8000/admin/faults/bureau
```

`POST /admin/reset` restores the seed data and clears all faults.

## Seed data

`app/seed.json` holds five customers and applications that match the UX prototype (`LN-2026-0412` Kaveri Packaging with 6 years of banking history, `LN-2026-0418` Mehta Agro with 3 years, and so on). Add rows to that file, for example to match the 50 sample applications, and restart or call `/admin/reset`.

## Data handling

All data is synthetic. Customers are identified by a tokenised `customer_id` and accounts by an account token. The services never take or return PAN, Aadhaar or real account numbers, which matches the design where the PII tokeniser runs before anything leaves the bank boundary.

AI coding assistant used to scaffold this service: Claude Code.
