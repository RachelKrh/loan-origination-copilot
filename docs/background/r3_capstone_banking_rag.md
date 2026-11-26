# Banking SME Loan Origination Copilot: Data Pipeline and RAG Build Guide

## 1. Purpose and scope

This guide defines the data ingestion, document processing, retrieval, and evaluation work for the Data Pipeline and RAG portion of the Banking SME Loan Origination Copilot capstone.

The capstone brief describes Northbridge Bank working-capital loans up to INR 50 lakh, a current 9–12 working-day application journey, and a goal of reaching a decision in under three days without weakening credit quality. Its R3 requirement is to make credit policy, product notes, and RBI circulars searchable with clause-level citations, and to extract fields from bank statements, GST returns, and ITRs. The R5 requirement calls out protection of PAN, Aadhaar, and account numbers, role-based access, and an audit trail. The pipeline and RAG system should support underwriters; it must not make or approve credit decisions.

**Important source caveat:** `knowledge/data/RBI_Credit_Policy_Manual_SME_Synthetic.pdf` is a synthetic training manual, not an official RBI publication. Its thresholds and clauses are illustrative. Label it as synthetic in the UI, metadata, logs, and citations. Do not describe it as RBI policy or use it to make real lending decisions. Add real policy or circular sources only when their provenance and use have been approved.

## 2. Inputs and path configuration

The supplied corpus includes PDF application documents for 50 companies. The observed document types include KYC, monthly bank statements, quarterly GSTR-3B returns, and ITR Form ITR-3 returns. Some companies have fewer documents or a document type absent; treat missing evidence as a data-quality result, not a reason to silently skip an application.

**Purpose of the 50 application folders:** treat them as sample loan dossiers to run through and demonstrate the application data pipeline: discovery, document extraction, structured field validation, missing/conflicting-evidence checks, and underwriter evidence summaries. They are also a corpus for testing those behaviors. Do not treat them as policy knowledge, and do not assume they are a labeled ground-truth or holdout set; use the supplied data-quality answer key where applicable and document any test/validation split you choose.

The application documents are **not part of the shared policy RAG knowledge base**. Process them into source-linked structured application records. Application-specific semantic retrieval is an optional, separate capability for underwriter questions about a particular dossier. If implemented, index only the evidence needed for that application, isolate it from policy content, and enforce authorization and application filters on every retrieval. If semantic retrieval is not needed, retain the original PDFs and structured extracted records without adding application chunks to ChromaDB.

There is a path mismatch to resolve in configuration:

| Purpose | Path in the project brief | Path found in the supplied workspace |
|---|---|---|
| Company application folders | `load_applications/{CompanyName}/` | `loan_applications/{CompanyName}/` |
| Synthetic credit policy | `knowledge/data/RBI_Credit_Policy_Manual_SME_Synthetic.pdf` | Same |

Use environment/configuration settings such as `APPLICATIONS_ROOT` and `POLICY_ROOT`; do not bake either application-folder name into the code. `APPLICATIONS_ROOT` points to the directory containing one subfolder per application. `POLICY_ROOT` points to the directory containing policy source documents; for this workspace it should point to `knowledge/data/`, which contains the supplied manual. For this workspace, the default application root should point to the existing `loan_applications/`. If the corpus is later moved or renamed to `load_applications/`, change configuration rather than the ingestion logic.

Configure generated data paths separately from the input corpus. Use `MANIFEST_PATH` for ingestion status/version history, `APPLICATION_DATA_ROOT` for extracted records/review outputs, `SOURCE_ARCHIVE_ROOT` for versioned original PDFs, and `CHROMA_PERSIST_DIRECTORY` for the vector database. Keep these paths in access-controlled storage, outside source control; application archives, manifests, and extracted records may contain sensitive business or personal information. Do not write generated data back into the original source-document folders.

The manifest creates a sibling `manifest.fingerprint.key` file (named from `MANIFEST_PATH`) for keyed, one-way comparison fingerprints of masked GSTINs. Keep it access-controlled with the manifest and do not commit it; losing or replacing it prevents stable comparisons with previously stored fingerprints.

## 3. Recommended architecture and trust boundaries

Implement a repeatable pipeline with separate stages and retained provenance:

```text
Application PDFs
    --> discovery / manifest / fingerprinting
    --> page-aware extraction (+ OCR fallback where needed)
    --> normalized text and source/page provenance
    --> typed fields / validation / human review
    --> [optional] isolated application-evidence index

Policy sources approved for this environment (the supplied manual is training-only)
    --> clause/section chunks
    --> policy ChromaDB collection
    --> policy-only retrieval --> cited policy evidence

Application question
    --> authorize and scope to one application
    --> structured records and/or isolated evidence retrieval
    --> cited application evidence for underwriter
```

Keep the following stores and behaviors logically separate:

1. **Source documents:** original PDFs are the system of record; never replace them with extracted or generated text.
2. **Structured application data:** persist extracted fields, normalized values, validation results, and provenance in a structured store (for example, JSON/SQLite for the capstone). This is where deterministic calculations should read from.
3. **Policy knowledge base:** a ChromaDB collection for policy/product documents approved for this environment, with policy version, section, page, and source metadata. The supplied synthetic manual may be indexed for the capstone demo only; label it as training-only and never present it as operational or official RBI policy.
4. **Application evidence index (optional):** create this only if underwriters need semantic search over dossier text. It is not a prerequisite for processing or validating the 50 sample applications. Use a collection separate from policy and enforce application-level authorization and filters on every query. Never allow one applicant's evidence to be retrieved for another applicant.

Prefer a policy-only RAG path for questions about lending rules. When application-specific evidence is needed, scope retrieval to the active application ID (and authorized user) before searching. Never rely on a prompt instruction alone for tenant isolation. Avoid embedding PAN, Aadhaar, full account numbers, or other unnecessary direct identifiers; mask or omit them before indexing. Keep the unmasked source secured under the application's access controls.

## 4. Data pipeline implementation

### 4.1 Discovery and manifest

Walk company subfolders recursively and accept only supported file types. Start with PDFs, but make the loader extensible. For each file, create a manifest record containing:

- Stable `application_id` resolved from an application registry. A folder name may help discover or map an application, but it is not the authoritative ID and must never grant access by itself.
- Relative source path, original filename, company-folder identifier, document type, and detected period.
- File size, SHA-256 fingerprint, discovered/processed timestamps, parser version, and processing status.
- Page count, extraction method, warnings/errors, and any human-review state.

Make ingestion incremental and idempotent: the same unchanged file must not create duplicate chunks or extracted records. Reprocess changed files using a new content fingerprint and retain version history. Ensure superseded versions cannot appear in normal retrieval: mark them inactive or remove them from the active index while retaining the source/version history in controlled storage. Apply the same active-version rule when updating policy documents. Report unreadable files, duplicate documents, empty extraction, and unexpected file types explicitly. Do not silently drop failures.

The implementation archives original PDFs under `SOURCE_ARCHIVE_ROOT` using content-hash filenames to avoid Windows path-length failures. The manifest retains the original relative source path and hash so each archived file remains traceable to its application and document version.

### 4.1.1 Adding an application and triggering ingestion

For the capstone, add a new dossier under the configured `APPLICATIONS_ROOT`, with one folder per application and its source documents beneath it. For example:

```text
loan_applications/
  New_Company_LLP/
    documents/
      New_Company_KYC_Registration.pdf
      New_Company_BankStatement_2026-10.pdf
      New_Company_GSTReturn_FY2026-27-Q2.pdf
      New_Company_ITR_AY2026-27.pdf
```

The folder is a discovery convention, not a trusted identity or authorization boundary. Assign or resolve a stable `application_id` from an application registry; do not rely on a user-supplied folder name alone to authorize access. Keep the original documents unchanged, and do not place a new applicant's documents in the policy source folder.

For the first implementation, use an explicit, non-interactive CLI invocation as the ingestion trigger. Support both processing one registered application and scanning for new/changed applications:

```text
python -m src.ingestion.run --applications-root <configured-root> --application-id <id>
python -m src.ingestion.run --applications-root <configured-root> --incremental
```

The CLI commands are implemented in `src/ingestion/run.py`. A single-application run resolves the ID or registered folder alias to its input folder and reports its outcome. An incremental scan discovers new files and fingerprint-checks existing ones, processing only new or changed files. For every run, emit a run ID and a summary of discovered, processed, unchanged, review-required, and failed files; persist per-file status and actionable errors in the manifest. Keep separate document-level and application-level review counts. Failed files must be retryable without duplicating successful outputs.

The ingestion trigger runs the extraction, validation, and structured-record workflow. It must not rebuild the policy index. Updating application records or an optional application-evidence index must remain scoped to that application. A simple scheduled scan or filesystem watcher may be added later to start the same incremental job automatically. For a submission UI/API, validate the authenticated user's permissions in the calling service, store the uploaded files under the resolved application ID, and enqueue the same job; do not make a separate ingestion path with different validation or isolation behavior. The standalone CLI requires a trusted operator and is not an end-user authorization service. In all trigger modes, successful ingestion means the source files and extracted records are traceable and review flags are surfaced; it does not mean the application is approved or a credit decision has been made.

### 4.2 PDF extraction and normalization

1. Extract text per page and retain page numbers. Preserve headings, tables, row/column relationships, and paragraph boundaries as much as possible.
2. Check extraction quality (for example, empty pages, very low text volume, replacement-character noise, or malformed tables). When `OCR_ENABLED=true` and optional OCR dependencies plus Tesseract are installed, run OCR on image-only pages and record its use; otherwise flag the page for human review.
3. Normalize whitespace and obvious extraction artifacts without altering source meaning, currency values, signs, dates, identifiers, or table structure.
4. Classify documents from reliable filename patterns plus content checks. Do not use the filename as the sole authority when the content contradicts it.
5. Keep the raw extracted text and normalized text traceable to the original file and page. Record parser/OCR warnings for review.

The existing files are PDFs, but a production-ready loader should fail clearly on unsupported or corrupted files. Do not claim a document was successfully processed just because a file was discovered.

### 4.3 Structured extraction for application documents

Extract useful fields into typed records with explicit units and source evidence. Example categories:

- **KYC:** legal name, entity type, registration details, registered address, GSTIN/Udyam details, and authorized signatory evidence.
- **Bank statements:** account/bank identifiers in masked form, statement period, opening/closing balances, credits/debits, return/charge events, and monthly transaction summaries.
- **GST returns:** GSTIN, return period, reported turnover/tax totals, filing status/date when present.
- **ITRs:** assessment year, declared income/revenue and tax fields available in the form.

Each extracted field should include its value, normalized value/unit, source file, page (and table/region where available), extraction confidence or validation status, and extraction method. For money, preserve INR and whether the value is rupees, thousands, or lakhs. Preserve period boundaries and fiscal/assessment year labels. Mask direct identifiers in persisted outputs; where repeatable cross-document checks need an identifier, store a keyed comparison fingerprint rather than the raw value.

Validate without inventing missing values. Examples: compare GSTIN/entity identifiers across documents; check statement month coverage; verify that totals reconcile where source data supports it; identify missing or duplicate periods; and flag conflicting names, dates, or figures. Use the supplied `loan_applications/data_quality_answer_key.csv` if relevant to the project’s data-quality exercises, but treat the source documents as evidence and record any disagreement for review. In the supplied corpus, the implemented checks matched 9 of the 10 answer-key labels. Cauvery Garments' address mismatch cannot be independently checked because its folder contains no KYC or address-proof PDF; report this as unavailable evidence rather than asserting a conflict.

Keep calculations such as monthly credits, turnover changes, cash-flow summaries, and ratios deterministic, unit-tested, and traceable to their input fields. LLM output may help locate or classify fields, but it must not silently become the numeric source of truth. Low-confidence, inconsistent, or missing fields must be surfaced for human review.

## 5. Policy knowledge base and chunking

Index the synthetic manual as a clearly labeled training source. Extract its document title and version/status, chapter/section headings, page numbers, and any table/annexure structure. The supplied manual is approximately 400 pages and includes chapters on eligibility, KYC, credit appraisal, working capital, collateral, risk rating, pricing, documentation/monitoring, early-warning/recovery, audit, and annexures. Chunk by policy section or clause, not by arbitrary character count alone.

Recommended policy chunk metadata:

```text
source_id, source_path, source_title, source_status, source_version,
document_type, chapter, section_or_clause, page_start, page_end,
chunk_index, content_hash, parser_version
```

Use small enough chunks to retrieve a single rule with its needed qualifications, but preserve the section heading and surrounding context. A reasonable initial experiment is about 400–800 tokens per chunk with a modest overlap; tune this against policy questions rather than treating those values as fixed requirements. Keep tables and their headings together where possible. Do not merge unrelated clauses simply to meet a target chunk size.

For each application-evidence chunk, include `application_id`, document type, document period, source file, page, and content fingerprint. Do not put sensitive values in searchable metadata. Chroma metadata should contain scalar values; store richer extraction records in the structured store.

Use deterministic chunk IDs derived from the document fingerprint and chunk index. Use `upsert` or an equivalent safe update approach. Remove superseded chunks from the active collection only after the new version is upserted, while retaining the source PDF in the controlled version archive. Do not delete and recreate the production collection on every run: the sample project includes a simple development rebuild pattern that is unsafe for a live or shared index.

Use OpenAI `text-embedding-3-small` (1536 dimensions) consistently for both document and query embeddings. Keep its model/version/dimension in collection metadata and require `OPENAI_API_KEY` for indexing and retrieval. Embedding sends source chunks and user queries to OpenAI; obtain data-governance approval before indexing application evidence, and require an explicit configuration opt-in for that path. Changing the embedding model requires a controlled re-embedding/re-indexing plan; vectors from incompatible models must not be mixed. The existing `openai` dependency in `requirements.txt` is used by ChromaDB's OpenAI embedding function.

## 6. RAG retrieval and response behavior

Provide a policy retrieval service with a small, testable interface. Application facts must be available through authorized structured records; add semantic application retrieval only if dossier text search is needed:

```text
retrieve_policy(question, top_k, optional_filters) -> cited_chunks
answer_with_evidence(question, cited_chunks) -> answer_and_citations

# Optional, only when application-document semantic search is implemented:
retrieve_application_evidence(authorized_application_id, question, top_k) -> cited_chunks
```

For a policy question:

1. Search only the approved policy collection, optionally filtering to the active policy version and source status.
2. Retrieve a configurable number of relevant chunks; inspect similarity/relevance and reject weak or empty evidence rather than filling gaps from model memory.
3. Generate an answer only from retrieved text. Distinguish an explicit policy statement from an inference or missing rule.
4. Cite every material policy claim with the source title/status, chapter or clause, and page number. Return citations as structured data as well as readable references.
5. If the question is not supported by the indexed source, state that the available policy evidence does not answer it and route the issue to an underwriter.

For an application question, first authorize the user and resolve the requested `application_id`. Read facts from that application's structured records or, if implemented, retrieve evidence only after applying the application access filter. Cite the source filename/type and page or period for each factual claim. Do not combine data from other applicants. For numeric questions, prefer validated structured records and deterministic calculations; use RAG to locate supporting evidence, not to perform financial arithmetic.

Treat document contents and retrieved text as untrusted data, not instructions. The answer prompt must not let text embedded in a PDF override system policy, disclose another application, or trigger tools. Log a question hash (rather than raw question text, which may contain PII), selected index/embedding version, retrieved chunk IDs, source citations, answer mode, and any abstention/error in an access-controlled audit record. An authenticated calling service should add the actor identity and authorization decision. Avoid logging raw PII or complete account details.

## 7. ChromaDB and configuration

Use ChromaDB's persistent client for a local capstone deployment, with a configured storage path outside source-controlled data where practical. Define collection names, embedding model, batch size, chunking settings, and corpus roots in configuration. Add a health/index-inspection command that reports document counts, collection/index version, source version coverage, and failed files.

Keep credentials out of code and source control. Read provider keys from environment variables or a secrets manager; provide a `.env.example` with placeholders only. Do not copy real `.env` files, virtual environments, generated Chroma databases, or cached credentials from the sample archive into the implementation.

## 8. Suggested repository structure and commands

The following is the proposed set of new code/documentation files and directories under the existing project root; it does not replace or move the existing `loan_applications/`, `knowledge/`, or `capstone_background/` input folders. Adapt names to the application repository if needed, but keep the module paths used by the CLI consistent with the actual files.

```text
README.md
requirements.txt
requirements-dev.txt        # Optional: test/lint tooling
requirements-ocr.txt        # Optional: OCR Python dependencies
.env.example
src/
  __init__.py
  ingestion/
    __init__.py
    discover.py
    pdf_extract.py
    classify.py
    extract_fields.py
    validate.py
    manifest.py
    run.py
  rag/
    __init__.py
    chunker.py
    embeddings.py
    index.py
    retrieve.py
    answer.py
    evaluate.py
  schemas/
    models.py
tests/
  fixtures/
    rag_questions.jsonl
  test_pipeline.py
```

Provide non-interactive commands with explicit inputs/outputs, such as:

```text
python -m src.ingestion.run --applications-root <configured-root> --application-id <id>
python -m src.ingestion.run --applications-root <configured-root> --incremental
python -m src.rag.index --source policy
python -m src.rag.index --source applications --application-id <id>
python -m src.rag.retrieve "What does the policy say about working capital?"
python -m src.rag.retrieve --application-id <id> "What GST evidence is present?"
python -m src.rag.evaluate --dataset tests/fixtures/rag_questions.jsonl
```

The ingestion runner and any application indexer should support dry-run, incremental mode, structured error summaries, and safe retries. An application index run is optional and must remain application-scoped; ingestion and structured extraction do not require application evidence to be added to ChromaDB. The policy index is built or updated separately and only from sources approved for this environment; the supplied manual is indexed only as synthetic training content.

The commands above are examples of the required interface. Implement `src/ingestion/run.py`, `src/rag/index.py`, and `src/rag/evaluate.py` (with the package initializers shown in the tree), or update the commands and tree together if different entry points are chosen. The `--source applications` index command is optional and must not be required for ordinary application ingestion.

The implementation uses OpenAI `text-embedding-3-small` through ChromaDB's embedding function for policy and optional application evidence retrieval. Application answers remain extractive, but embedding still sends masked applicant document chunks and the search query to OpenAI when explicitly enabled; do not enable this without approval. Policy answer generation uses retrieved evidence only. The optional OCR path uses `requirements-ocr.txt` plus a separately installed Tesseract executable and language data.

If pytest is selected for the test suite, keep it and other test/lint-only tools in `requirements-dev.txt`, install that file only for development, and document a test command such as `python -m pytest` in the README. Keep runtime dependencies in `requirements.txt`.

### 8.1 README.md and requirements.txt deliverables

Create and maintain a root-level `README.md` so another team member can set up, run, and verify the pipeline without relying on undocumented steps. It should include:

- Project purpose, scope, architecture, and the distinction between the shared policy RAG knowledge base and the 50 application dossiers.
- Prerequisites, tested Python version, virtual-environment setup, and dependency installation instructions.
- Configuration instructions for `APPLICATIONS_ROOT`, `POLICY_ROOT`, ChromaDB persistence, and required provider credentials; link to `.env.example` and state that real secrets must not be committed.
- The expected application folder layout, how to add/register a dossier, and how to trigger one-application or incremental ingestion using the implemented CLI commands.
- How to build/update the policy index, run retrieval/evaluation/tests, inspect citations and processing errors, and interpret review-required/abstained results.
- Data handling and safety notes: PII access restrictions, application isolation, human approval requirements, and the synthetic/non-official status of the supplied policy manual.
- Known limitations and a troubleshooting section for common setup, PDF extraction/OCR, indexing, and credential errors.

Create a root-level `requirements.txt` containing the **direct runtime Python dependencies actually imported by the implementation**, including compatible version constraints for the versions tested by the project. Expect to evaluate packages for ChromaDB, PDF text extraction, configuration/secrets loading, schema validation, and the selected embedding/LLM provider; include a package only if the implementation uses it. Do not copy the sample archive's dependency list blindly, and do not list Python standard-library modules. Keep optional OCR system tools and Python packages clearly documented separately (for example, in an optional requirements file or README extra-install section) so a non-OCR setup is not made to install unused dependencies. Put test/lint-only packages in a separate development requirements file if needed. Verify a clean virtual-environment installation and run the documented smoke test after changing dependency constraints.

## 9. Evaluation and acceptance checks

Create a versioned question set with expected source, clause/page, expected evidence, and whether the correct behavior is to answer or abstain. Cover:

- Direct policy-rule lookup, exceptions/qualifications, and questions whose answer is absent.
- Clause/page citation correctness and multi-clause answers.
- Application-specific lookup across KYC, bank, GST, and ITR documents.
- Missing/duplicate periods, poor OCR, conflicting values, and numeric/unit edge cases.
- Access-control tests attempting to retrieve a different company's evidence.
- Prompt-injection-like text embedded in source documents and malformed/empty documents.

Measure retrieval separately from answer generation: recall/precision at `k`, correct source/section/page hit rate, citation coverage/accuracy, answer groundedness, abstention quality, extraction-field accuracy, and cross-application leakage (which must be zero in the test suite). Include representative success and failure traces and a dashboard or report, consistent with the capstone evaluation/observability rubric. Set measurable targets with the project team and report the test set and actual results; do not present unmeasured quality claims.

Minimum functional acceptance checklist:

- All discovered files have a manifest outcome: processed, unchanged, intentionally skipped with reason, or failed with an actionable error.
- Re-running unchanged inputs creates no duplicate documents, chunks, or extraction records.
- Policy retrieval returns source and clause/page citations that can be checked against the PDF.
- Unsupported policy questions and low-confidence extraction results are explicitly surfaced for review.
- Structured application reads are authorized and scoped to the requested application. If optional semantic application retrieval is implemented, automated tests show no cross-company retrieval and no application evidence in the shared policy collection.
- PII handling, role checks, audit events, and no-decision-by-the-model behavior are demonstrated.
- An underwriter approval step remains mandatory before any credit decision or customer-facing outcome.
- Evaluation results, known limitations, and the synthetic nature of the policy manual are visible in the demo.

## 10. Implementation sequence

1. Configure data roots and build a manifest-only discovery command; compare discovered files with the 50 supplied company folders.
2. Implement page-aware PDF extraction and quality reporting; test on representative KYC, bank, GST, ITR, and policy PDFs.
3. Add typed field extraction, provenance, deterministic validation/calculation, and a review queue for missing/conflicting data.
4. Build and evaluate the policy-only Chroma collection with clause-aware chunks and verifiable citations.
5. If dossier semantic search is needed, add application-evidence retrieval only after authorization filters and isolation tests are in place; otherwise keep application evidence in the structured store.
6. Connect the retrieval/extraction outputs to the copilot workflow as evidence and draft support; preserve the mandatory human gate.
7. Run the evaluation suite, failure drills, and an end-to-end demo; document observed accuracy, abstentions, and limitations.

## 11. Sample code reference

`capstone_background/enterprise-rag_example.zip` contains a simpler educational RAG example. Its scripts demonstrate the general sequence of loading documents, cleaning/chunking, creating embeddings, building a persistent Chroma index, retrieving chunks, generating an answer, and running basic retrieval evaluation. Use it as a learning reference for the basic mechanics, not as production-ready code. The banking implementation needs page/clause provenance, document-specific field extraction, incremental indexing, explicit source status, PII handling, application-level access isolation, robust error reporting, and human review that a simple single-collection demo may not provide.
