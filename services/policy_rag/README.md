# SME Loan Origination Copilot: R3 - Data Pipeline and RAG

This repository implements the capstone's document ingestion and policy retrieval support. It is an underwriter-assistance component; it does not approve or decline loans.

## Data boundaries and caveats

- `loan_applications/` contains the 50 supplied sample dossiers. Ingest these into source-linked structured records for extraction and validation. They are not shared policy knowledge and are not assumed to be ground-truth labels.
- `knowledge/data/` contains the supplied credit policy manual. It is synthetic training material, not official RBI policy. The policy index labels its source as `synthetic_training_only`.
- Policy and application evidence use separate ChromaDB collections. Application vector search is disabled by default; enable it only for an authorized capstone demonstration.
- Application IDs are registered in the local manifest when folders are discovered. Folder names are aliases for ingestion convenience, not authorization. Any UI/API must authorize the user and resolve access before calling application retrieval.
- Extracted application JSON and the SQLite manifest may contain sensitive business data. Keep generated files under access-controlled `runtime/` and do not commit them.

## Prerequisites and setup

Python 3.12 is the tested runtime in the supplied workspace. Create and activate a virtual environment:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
notepad .env
```

For **Command Prompt (`cmd.exe`)**, use:

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
python -m pip install -r requirements-ocr.txt
copy .env.example .env
notepad .env
```

Set your own `OPENAI_API_KEY` in `.env`. The RAG index uses OpenAI's `text-embedding-3-small` model (1536 dimensions) for both document and query embeddings through ChromaDB's OpenAI embedding function. The key is required for indexing and retrieval; these operations send text to OpenAI and incur usage charges. With the key configured, policy answers may also use the configured OpenAI chat model. Application evidence is also sent to OpenAI when application RAG is enabled, so its indexing and queries require the separate explicit `ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS=true` opt-in. Confirm that your data-handling rules permit this before enabling it. Never put a real key in source control.

The `openai` package is already listed in `requirements.txt`; ChromaDB provides the OpenAI embedding function. Do not copy a real key into `.env.example` or commit `.env`.

This follows the supplied `capstone_background/enterprise-rag_example.zip` embedding example, which calls OpenAI's Embeddings API with `text-embedding-3-small`; this implementation uses ChromaDB's OpenAI embedding integration so the same model is applied consistently when adding and querying vectors.

## Configuration

`.env` is optional when the same variables are supplied in the process environment; environment variables take precedence. Configure `OPENAI_API_KEY` through one of these methods before indexing or retrieval. Other defaults are project-root-relative:

| Variable | Default | Meaning |
|---|---|---|
| `APPLICATIONS_ROOT` | `loan_applications` | Folder containing one subfolder per application |
| `POLICY_ROOT` | `knowledge/data` | Approved-for-this-environment policy PDF directory |
| `APPLICATION_DATA_ROOT` | `runtime/application_data` | Structured application output |
| `SOURCE_ARCHIVE_ROOT` | `runtime/source_archive` | Versioned copies of original source PDFs |
| `MANIFEST_PATH` | `runtime/manifest.sqlite3` | Registry, file statuses, ingestion runs, and audit events |
| `CHROMA_PERSIST_DIRECTORY` | `runtime/chroma` | Persistent vector database |
| `POLICY_COLLECTION` | `banking_sme_policy` | Shared policy collection |
| `APPLICATION_COLLECTION` | `banking_sme_application_evidence` | Separate optional application-evidence collection |
| `ENABLE_APPLICATION_RAG` | `false` | Enables application evidence indexing/retrieval |
| `ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS` | `false` | Explicit opt-in before applicant evidence/query text is sent to OpenAI for embeddings |
| `RAG_MAX_DISTANCE` | `0.75` | Maximum cosine distance for `text-embedding-3-small` retrieval; calibrate using the evaluation set |
| `OPENAI_API_KEY` | unset | Required for embedding indexing/retrieval; also used for generated policy answers |
| `OPENAI_CHAT_MODEL` | `gpt-4o-mini` | Optional answer model |
| `OCR_ENABLED` | `false` | Enables OCR for image-only pages |
| `OCR_LANG` | `eng` | Tesseract language code for OCR |

Generated data paths should remain outside original source folders and source control. Protect the manifest, its generated `manifest.fingerprint.key`, extracted application output, and archived original documents with operating-system access controls appropriate for the environment. The manifest tracks file versions/status and original relative paths; the archive stores original PDF bytes under content-hash filenames to avoid Windows path-length limits. A keyed fingerprint allows repeatable identifier comparisons without storing the raw GSTIN in the manifest; preserve the key with the manifest and do not commit it.

## Add and ingest an application

Add a folder and documents under the configured applications root:

```text
loan_applications/
  New_Company_LLP/
    documents/
      New_Company_KYC_Registration.pdf
      New_Company_BankStatement_2026-10.pdf
      New_Company_GSTReturn_FY2026-27-Q2.pdf
      New_Company_ITR_AY2026-27.pdf
```

First discovery (or incremental processing) registers folders and generates application IDs:

```powershell
python -m policy_rag.ingestion.run --incremental
```

Command Prompt:

```bat
python -m policy_rag.ingestion.run --incremental
```

The command reports a run ID and counts for discovered, processed, unchanged, review-required, and failed items. To process one registered ID or its folder alias:

```powershell
python -m policy_rag.ingestion.run --application-id New_Company_LLP
python -m policy_rag.ingestion.run --application-id <registered-application-id>
```

Command Prompt:

```bat
python -m policy_rag.ingestion.run --application-id New_Company_LLP
set APP_ID=replace-with-registered-application-id
python -m policy_rag.ingestion.run --application-id %APP_ID%
```

Add `--dry-run` to inspect work without writing the manifest or application output. Incremental ingestion skips unchanged fingerprints and reprocesses changed PDFs. Extraction errors are saved as failed manifest entries and returned in the summary; fix the source and rerun. Missing or conflicting evidence is reported for human review, never interpreted as an approval decision.

## Build the policy index and retrieve answers

Index approved policy documents (the supplied manual is training-only):

```powershell
python -m policy_rag.rag.index --source policy
```

Command Prompt:

```bat
python -m policy_rag.rag.index --source policy
```

Policy chunks are embedded and upserted in batches of 50 to stay below the embedding API's per-request token limit. If a batch fails, rerun the index command; deterministic chunk IDs make successfully written batches safe to upsert again.

Ask a policy question and receive evidence/citations:

```powershell
python -m policy_rag.rag.retrieve "What does the manual say about working-capital assessment?"
```

Command Prompt:

```bat
python -m policy_rag.rag.retrieve "What does the manual say about working-capital assessment?"
```

With `OPENAI_API_KEY` configured, the command embeds the query, retrieves evidence, and uses the configured chat model to answer only from that evidence and cite material claims. Weak/empty retrieval abstains. Check source title/status, section, and PDF page; do not present the synthetic manual as operational RBI guidance.

Application semantic indexing is optional and off by default. To enable it, set `ENABLE_APPLICATION_RAG=true`, ensure application text is masked before indexing, and ingest the application. Index and query by the registered application ID:

Because this mode sends masked document chunks and the search query to OpenAI for embeddings, also set `ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS=true` only if that data transfer is approved. The answer remains extractive; the opt-in applies to embeddings only.

```powershell
python -m policy_rag.rag.index --source applications --application-id <registered-application-id>
python -m policy_rag.rag.retrieve --application-id <registered-application-id> "What GST return evidence is present?"
```

Command Prompt:

```bat
set APP_ID=replace-with-registered-application-id
python -m policy_rag.rag.index --source applications --application-id %APP_ID%
python -m policy_rag.rag.retrieve --application-id %APP_ID% "What GST return evidence is present?"
```

The command enforces an exact `application_id` metadata filter. It is not a substitute for user authorization; only trusted callers that have already authorized the user/application may invoke it. Never add application documents to the shared policy collection.

## Evaluation and tests

The initial retrieval cases are in `tests/fixtures/rag_questions.jsonl`:

```powershell
python -m policy_rag.rag.evaluate --dataset tests/fixtures/rag_questions.jsonl --top-k 5
python -m pytest
```

Command Prompt:

```bat
python -m policy_rag.rag.evaluate --dataset tests/fixtures/rag_questions.jsonl --top-k 5
python -m pytest
```

The evaluator reports source recall at `k`, page-citation coverage, and abstention on a small unanswerable-question check. It requires `OPENAI_API_KEY` because queries are embedded with `text-embedding-3-small`. Expand this dataset with manually checked clause/page references and report performance before claiming quality. The supplied `loan_applications/data_quality_answer_key.csv` is a validation reference, not a substitute for inspecting source PDFs. On the supplied application corpus, current validation rules matched 9 of the 10 answer-key labels. Cauvery Garments' address conflict is not verifiable from its folder because no KYC or address-proof PDF was supplied; the application is flagged for review only where the available sources support a finding.

## Current limitations and troubleshooting

- OCR is optional and disabled by default. Image-only pages receive warnings unless the optional OCR dependencies and Tesseract executable are installed and `OCR_ENABLED=true`.
- Field extraction uses transparent label/pattern rules and does not cover every document layout. Validate totals, periods, units, and conflicting identifiers against the source; low-confidence coverage needs human review.
- The borrowing-authority check emits a review flag when no board/partner resolution file is detected. Confirm whether that evidence is required under the relevant entity checklist; this filename-based check is not a legal determination.
- Chroma collections record the embedding model and dimensions. If a configured collection contains vectors from the previous local-hash embedding, the indexer preserves it and creates a `_te3s` collection for `text-embedding-3-small`; indexing and retrieval then use that versioned collection. Review the indexer's reported collection name before troubleshooting retrieval.
- OCR is optional. Install `requirements-ocr.txt`, install the Tesseract executable and required language data, then set `OCR_ENABLED=true`. Set `TESSERACT_CMD` if the Tesseract executable is not on `PATH`. If unavailable, scanned pages remain flagged for review rather than silently treated as extracted.
- If indexing fails, verify ChromaDB installation and writable storage. If retrieval abstains too often, inspect returned distances and tune `RAG_MAX_DISTANCE` using the evaluation set.
- `OPENAI_API_KEY` is required for embedding indexing/retrieval. Missing or invalid credentials must be corrected; the RAG code does not fall back to local embeddings.
- If application ingestion reports `APIConnectionError` during embedding upsert, the PDF extraction and structured output are retained, and the run reports `embedding_status: failed`. Check internet access, firewall/proxy, DNS, and TLS certificate configuration, then rerun the same `--application-id` command. Upserts use stable chunk IDs, so a retry updates already-written chunks instead of duplicating them. Do not disable TLS certificate verification to work around a network issue.
- For failed ingestion, inspect the JSON summary and SQLite manifest. Check that the PDF opens, contains extractable text, and is readable by the configured Python environment.

## HTTP API (used by the copilot)

`policy_rag/api.py` serves the policy manual at section (clause) level. The copilot's Policy and Memo agents call it through `RAG_BASE_URL` (`RemoteRagRetriever` in `src/loan_agents/rag/retrieve.py`).

```bash
.venv/bin/uvicorn policy_rag.api:app --app-dir services/policy_rag --port 8200
```

| Endpoint | Purpose |
|---|---|
| `GET /health` | Backend in use, section and chunk counts, manual name, version (`CPM-2026`) |
| `POST /search` | `{"query", "top_k": 1-20, "filters": {"clause_id"?}}` returns `{"backend", "chunks": [...]}` |
| `GET /clauses` | Every clause: `clause_id`, title, chapter, page range |
| `GET /clauses/{clause_id}` | The whole section text, so a quoted sentence can be verified by substring; `404` if unknown |

- **Clause IDs** are section numbers (`6.1`) and annexures (`AnnexA`–`AnnexC`). `python -m policy_rag.sections` parses the 412-page manual into 147 sections and about 2,000 chunks of roughly 180 words. It caches the result in `var/policy_sections.json` (override with `POLICY_SECTIONS_PATH`), keyed by the PDF's sha256. A build takes about 2 seconds.
- **Backends:**
  - `openai-embeddings` uses R3's Chroma index (`text-embedding-3-small`) when `OPENAI_API_KEY` is set and the index exists at `CHROMA_PERSIST_DIRECTORY`. Any error falls back to lexical for that request, and the response reports `lexical (fallback: <error>)`.
  - `lexical` is BM25 over the chunks, with section titles weighted twice. It makes no external calls and is always available.
- **Settings:** `POLICY_PDF`, `POLICY_VERSION` (default `CPM-2026`), and `RAG_API_KEY` (optional; if set, callers must send `x-api-key`).
- **Retrieval eval:** `eval/policy_retrieval_20.yaml` holds 20 underwriter questions, and `tests/test_api.py` asserts a top-3 hit rate of at least 85%. The lexical backend scores 90% at top-1 and 95% at top-3. The one miss is "minimum business vintage": the synthetic manual never uses that phrase.
