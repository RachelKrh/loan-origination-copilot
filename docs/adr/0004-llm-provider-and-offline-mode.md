# ADR 0004: Azure OpenAI with a labelled offline writer; no vision model on raw scans

**Status:** accepted · **Date:** 2026-11-22 (Azure chosen in `.env.example`; confirm the tenant with R2 and the mentors)

**Decision.** `llm.py` is the only model gateway. It uses versioned prompt files (`prompts/*.md`), Pydantic structured output, and a hard PII assertion on every rendered prompt. Without keys, or on any model error, it uses a deterministic template writer recorded as `model="offline-template"` in the audit log. Scanned documents are OCR'd locally (Tesseract). Raw images are never sent to an external vision model, because they contain unmasked PII (rule 4).

**Consequences.** The demo runs anywhere and never depends on model availability. Turning on a vision fallback would need an approved in-tenant deployment and its own ADR.
