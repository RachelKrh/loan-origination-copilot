# Data inventory

All data is synthetic. The 842 sample PDFs contain no PAN or Aadhaar values; this was checked by pattern scan in `scripts/build_demo_data.py` / eval.

| Data | Location | Purpose | Source | Contains PII? | Retention |
|---|---|---|---|---|---|
| 50 loan dossiers (842 PDFs) | `data/applications/<folder>/documents/` | Inputs to the copilot | Supplied (synthetic) | Names of signatories and partners, addresses, account numbers (synthetic); masked on ingest | Repo (read-only) |
| Data-quality answer key | `data/applications/data_quality_answer_key.csv` | Ground truth for 10 flawed files | Supplied | No | Repo |
| Application index | `data/applications/index.json` | LN-2026-xxxx → folder, customer, planted scenario | `scripts/build_demo_data.py` | No | Repo |
| Demo re-uploads (3 PDFs) | `data/demo_uploads/<app_id>/` | Applicant's round-2 documents for Malabar, Bhadra and Ozone | `scripts/build_demo_data.py` (balances chain to the real statements) | Synthetic names and addresses | Repo |
| Credit policy manual (412 pages) | `data/policy/RBI_Credit_Policy_Manual_SME_Synthetic.pdf` | Policy RAG | Supplied; "synthetic training only" | No | Repo |
| Mock bank seed | `services/mock_services/app/seed.json` | LOS applications, bureau, core banking (accounts as tokens), KYC status | Built from the dossiers plus synthetic bureau/relationship data | No real identifiers (customer and account tokens) | Repo |
| Policy sections cache | `var/cache/policy_sections.json` | 147 sections, 1,975 chunks | `policy_rag.sections` | No | Rebuilt any time |
| Chroma index (optional) | `var/chroma` | Embedding retrieval | `make index` (OpenAI or Azure embeddings) | No (policy only) | Rebuilt any time |
| Stored documents | `var/docs/<app>/*.json` | Masked text, tables and code-extracted fields used by the agents | Document Store | Masked tokens; GSTIN and addresses as keyed fingerprints; accounts last 4 | Runtime volume; `make demo-reset` |
| Original uploads | `var/docs/<app>/originals/`, `var/uploads/` | Underwriter and analyst viewer (each first view audited) | Dossiers or uploads | **Yes, unmasked**; never sent to a model or logged | Runtime volume. Production: the bank's DMS |
| Checkpoints | `var/checkpoints.sqlite` | LangGraph state per application | Orchestrator | Masked | Runtime volume |
| Workbench database | `var/copilot.db` | What the screens show (projection), plus decisions, edits and eval results | `workbench_sync.py`, backend | Masked | Runtime volume |
| Audit log | `var/audit/<app>.jsonl` and `copilot.db.audit_event` | Append-only trail (actor, step, model, prompt and rule versions) | All nodes, users | PII-scanned before every write | Production: per bank policy (TBD with compliance) |
| Captured prompts | `var/prompts/captured.jsonl` | Evidence for zero PII in prompts | `llm.py` | Masked; `assert_clean` before every call | Rotate with the audit log |
| Eval outputs | `eval/results/report.{md,json}` | Metrics, loaded into the Quality page | `make eval` | No | Repo |

## The 10 flawed files and how the copilot catches them

| App | Folder | Issue (answer key) | Caught as |
|---|---|---|---|
| LN-2026-0024 | Malabar Traders LLP | Bank statement 2026-03 absent | Checklist gap: 3 consecutive months; request drafted; never scored |
| LN-2026-0004 | Brahmaputra Metal Works | GST Q4 overstated 25% | R-GST-01 (§15.3) +25% vs 10%, and R-GST-02 (§5.3) |
| LN-2026-0019 | Konark Electricals | GSTIN differs in the last character | R-ID-01 (§15.4), R3 validator GSTIN_MISMATCH |
| LN-2026-0005 | Cauvery Garments | Address mismatch | No KYC pack at all: 5 checklist gaps. The address can't be verified without KYC (as R3 noted) |
| LN-2026-0039 | Sahyadri Construction | ITR 12% below GST | R-GST-02 (§5.3) −12% vs 5% |
| LN-2026-0003 | Bhadra Hospitality | Board resolution missing | Checklist gap: borrowing resolution |
| LN-2026-0020 | Kosi Mobile Accessories | Account holder name differs | R-ID-01 (§15.4), NAME_MISMATCH |
| LN-2026-0010 | Ellora Trading | Opening ≠ previous closing balance | R-CONT-01 (§5.4), BALANCE_BREAK |
| LN-2026-0017 | Jhelum Organic Farms | GST registration before incorporation | R-DATE-01 (§16.2), REGISTRATION_DATE_CONFLICT |
| LN-2026-0031 | Ozone Digital Marketing | GSTR-3B Q3 missing | Checklist gap: 3 of 4 quarters |

Planted seed scenarios (the documents are not edited):
- **Thar (0045):** requested INR 65 lakh, so REJECT.
- **Lonavala (0022):** bureau 642 and 95 DPD, so REJECT.
- **Ravi Bakery (0037):** bureau 684, so REFER.
- **Doon Hardware (0009):** KYC re-verification due, so REFER.
