"""Document Store: extract -> mask PII -> detect injection -> persist StoredDocument.

Raw files are never sent to a model. Only the masked text/tables are stored and used downstream.
Extraction methods:
  PDF with a text layer -> pdfplumber (text + tables)
  scanned PDF / image   -> Tesseract OCR if installed, else Azure vision (masked output), else
                           needs_human_review (a handled "bad document" failure)
  DOCX -> python-docx, XLSX -> openpyxl
Field extraction (PDF): R3's deterministic label/pattern extractor (services/policy_rag/policy_rag/ingestion)
reads the raw text in code. Before anything is stored, GSTINs and addresses are replaced by keyed
fingerprints (equality still works for cross-document checks) and account numbers are kept as last 4.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import shutil
import sys
from pathlib import Path

from loan_agents.common.models import ExtractionMethod, StoredDocument
from loan_agents.common.settings import get_settings
from loan_agents.guardrails import injection
from loan_agents.guardrails.pii import Masker

MIME = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
ALLOWED = set(MIME)
MAX_BYTES = 15 * 1024 * 1024
MIN_TEXT_CHARS = 40


_ADDRESS_FIELDS = ("business_address", "premises_address", "registered_office", "principal_place_of_business")


def _r3():
    """Import R3's extractor (services/policy_rag) lazily."""
    root = get_settings().data_dir.parent / "services" / "policy_rag"
    for cand in (root, Path(__file__).resolve().parents[3] / "services" / "policy_rag"):
        if cand.exists() and str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
    from policy_rag.ingestion.classify import classify_document
    from policy_rag.ingestion.extract_fields import extract_document_fields
    from policy_rag.ingestion.pdf_extract import extract_pdf_pages
    return extract_pdf_pages, classify_document, extract_document_fields


def fingerprint(value: str) -> str:
    key = get_settings().session_secret.encode()
    return hmac.new(key, " ".join(str(value).lower().split()).encode(), hashlib.sha256).hexdigest()[:16]


def _pdf_fields(path: Path) -> tuple[dict, str | None]:
    """Code-extracted fields with identifiers fingerprinted. Never raises (fields are best effort)."""
    try:
        extract_pdf_pages, classify_document, extract_document_fields = _r3()
        pages, _ = extract_pdf_pages(path)
        dtype = classify_document(path, "\n".join(p.text for p in pages))
        fields = extract_document_fields(path, dtype, pages)
    except Exception:  # noqa: BLE001
        return {}, None
    if "gstin" in fields:
        g = fields["gstin"]
        g["comparison_fingerprint"] = fingerprint(g["value"])
        g["value"] = g["normalized_value"] = f"GSTIN#{g['comparison_fingerprint'][:8]}"
        g["status"] = "masked"
    for k in _ADDRESS_FIELDS:
        if k in fields:
            fields[k]["value"] = fields[k]["normalized_value"] = f"ADDR#{fingerprint(fields[k]['value'])[:12]}"
            fields[k]["status"] = "masked"
    return fields, dtype


class DocumentRejected(ValueError):
    pass


def _store_dir(ref: str) -> Path:
    d = get_settings().data_dir / "docs" / ref
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pdf(path: Path) -> tuple[str, list, int]:
    import pdfplumber
    texts, tables = [], []
    with pdfplumber.open(path) as pdf:
        pages = len(pdf.pages)
        for p in pdf.pages:
            texts.append(p.extract_text() or "")
            for t in p.extract_tables() or []:
                tables.append([[(c or "").strip() for c in row] for row in t])
    return "\n".join(texts), tables, pages


def _docx(path: Path) -> tuple[str, list]:
    import docx
    d = docx.Document(str(path))
    text = "\n".join(p.text for p in d.paragraphs)
    tables = [[[c.text.strip() for c in row.cells] for row in t.rows] for t in d.tables]
    return text, tables


def _xlsx(path: Path) -> tuple[str, list]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    lines, tables = [], []
    for ws in wb.worksheets:
        lines.append(f"Sheet: {ws.title}")
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(cells):
                rows.append(cells)
                lines.append(" | ".join(cells))
        tables.append(rows)
    return "\n".join(lines), tables


def _images(path: Path):
    from PIL import Image
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return [p.to_image(resolution=200).original for p in pdf.pages[:10]]
    return [Image.open(path)]


def _ocr(path: Path) -> tuple[str, float | None, ExtractionMethod]:
    """Local OCR only. Returns (text, confidence, method); empty text => needs human review.

    Raw scans contain unmasked PII, so they are never sent to an external vision model
    (CLAUDE.md rule 4). Enable a vision fallback only for an approved in-tenant deployment.
    """
    if shutil.which("tesseract"):
        try:
            import pytesseract
            texts, confs = [], []
            for img in _images(path):
                data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
                confs += [float(c) for c in data["conf"] if str(c) not in ("-1", "")]
                texts.append(pytesseract.image_to_string(img))
            return "\n".join(texts), (sum(confs) / len(confs) / 100 if confs else 0.0), ExtractionMethod.OCR
        except Exception:  # noqa: BLE001 - unreadable scan => human review
            pass
    return "", 0.0, ExtractionMethod.OCR


def ingest(path: str | Path, application_ref: str, round_: int = 1,
           masker: Masker | None = None) -> StoredDocument:
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in ALLOWED:
        raise DocumentRejected(f"{path.name}: file type {ext} not allowed")
    if path.stat().st_size > MAX_BYTES:
        raise DocumentRejected(f"{path.name}: larger than {MAX_BYTES // 1_048_576} MB")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    masker = masker or Masker()

    tables: list = []
    pages, ocr_conf = 1, None
    fields, extractor_type = {}, None
    if ext == ".pdf":
        text, tables, pages = _pdf(path)
        method = ExtractionMethod.PDF_TEXT
        if len(text.strip()) < MIN_TEXT_CHARS:
            text, ocr_conf, method = _ocr(path)
        else:
            fields, extractor_type = _pdf_fields(path)
    elif ext == ".docx":
        text, tables = _docx(path)
        method = ExtractionMethod.DOCX
    elif ext == ".xlsx":
        text, tables = _xlsx(path)
        method = ExtractionMethod.XLSX
    else:
        text, ocr_conf, method = _ocr(path)

    hits = injection.detect(text)
    before = dict(masker.counts)
    masked_text = masker.mask(text)
    masked_tables = [[[masker.mask(c) for c in row] for row in t] for t in tables]
    needs_review = len(masked_text.strip()) < MIN_TEXT_CHARS or (ocr_conf is not None and ocr_conf < 0.6)

    # keep the original for authorised viewing (bank DMS in production); never sent to a model
    originals = _store_dir(application_ref) / "originals"
    originals.mkdir(exist_ok=True)
    original = originals / f"{sha[:12]}{ext}"
    if not original.exists():
        shutil.copyfile(path, original)

    doc = StoredDocument(
        doc_id=f"doc_{sha[:12]}", filename=path.name, mime=MIME[ext], sha256=sha, pages=pages,
        text=masked_text, tables=masked_tables, extraction_method=method,
        ocr_confidence=ocr_conf, injection_suspected=bool(hits), injection_matches=hits,
        pii_masked={k: v - before.get(k, 0) for k, v in masker.counts.items() if v - before.get(k, 0)},
        needs_human_review=needs_review, round=round_,
        source_file=str(original.relative_to(get_settings().data_dir)),
        fields=fields, extractor_doc_type=extractor_type,
    )
    (_store_dir(application_ref) / f"{doc.doc_id}.json").write_text(doc.model_dump_json(indent=1))
    return doc


def ingest_many(paths: list[str | Path], application_ref: str, round_: int) -> tuple[list[StoredDocument], list[str]]:
    masker = Masker()
    docs, errors = [], []
    for p in paths:
        try:
            docs.append(ingest(p, application_ref, round_, masker))
        except DocumentRejected as e:
            errors.append(str(e))
    return docs, errors


def application_index() -> dict:
    p = get_settings().applications_dir / "index.json"
    return json.loads(p.read_text()) if p.exists() else {}


def dossier_files(application_ref: str) -> list[Path]:
    """The documents submitted with the application (the bank's document management system)."""
    entry = application_index().get(application_ref)
    if not entry:
        return []
    d = get_settings().applications_dir / entry["folder"] / "documents"
    return sorted(p for p in d.glob("*") if p.suffix.lower() in ALLOWED)


def demo_upload_files(application_ref: str) -> list[Path]:
    """Prepared 'applicant re-upload' for the incomplete demo files (data/demo_uploads/<app_id>/)."""
    d = get_settings().demo_uploads_dir / application_ref
    return sorted(p for p in d.glob("*") if p.suffix.lower() in ALLOWED) if d.exists() else []


def original_path(doc: StoredDocument) -> Path | None:
    if not doc.source_file:
        return None
    p = (get_settings().data_dir / doc.source_file).resolve()
    root = get_settings().data_dir.resolve()
    return p if p.is_relative_to(root) and p.exists() else None


def save_uploads(application_ref: str, round_: int, uploads: list[tuple[str, bytes]]) -> tuple[list[Path], list[str]]:
    """Persist files uploaded through the UI/API. Returns (saved paths, rejection reasons)."""
    import re
    d = get_settings().data_dir / "uploads" / application_ref / f"round{round_}"
    d.mkdir(parents=True, exist_ok=True)
    saved, errors = [], []
    for name, data in uploads:
        safe = re.sub(r"[^\w.\-]", "_", Path(name).name)[:120] or "upload"
        if Path(safe).suffix.lower() not in ALLOWED:
            errors.append(f"{name}: file type not allowed")
        elif len(data) > MAX_BYTES:
            errors.append(f"{name}: larger than {MAX_BYTES // 1_048_576} MB")
        else:
            (d / safe).write_bytes(data)
            saved.append(d / safe)
    return saved, errors


def clear(application_ref: str) -> None:
    for d in (get_settings().data_dir / "docs" / application_ref,
              get_settings().data_dir / "uploads" / application_ref):
        if d.exists():
            shutil.rmtree(d)


def load(application_ref: str) -> list[StoredDocument]:
    d = get_settings().data_dir / "docs" / application_ref
    return [StoredDocument.model_validate(json.loads(p.read_text())) for p in sorted(d.glob("*.json"))] if d.exists() else []
