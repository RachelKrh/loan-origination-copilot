from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
from pathlib import Path
from typing import Any

from openai import APIConnectionError

from policy_rag.config import Settings
from policy_rag.ingestion.classify import classify_document
from policy_rag.ingestion.discover import discover_application_folders, discover_documents
from policy_rag.ingestion.extract_fields import extract_document_fields
from policy_rag.ingestion.manifest import Manifest
from policy_rag.ingestion.pdf_extract import extract_pdf_pages
from policy_rag.ingestion.validate import validate_application
from policy_rag.schemas.models import ExtractedDocument, serializable_document

PARSER_VERSION = "pdf-fields-v6"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_known(row: Any) -> dict[str, Any]:
    extracted = json.loads(row["extracted_json"] or "{}")
    extracted["warnings"] = json.loads(row["warnings_json"] or "[]")
    extracted["status"] = row["status"]
    return extracted


def _application_record(
    application_id: str,
    folder_name: str,
    documents: list[dict[str, Any]],
    issues: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "application_id": application_id,
        "folder_name": folder_name,
        "source_status": "synthetic_training_data",
        "documents": documents,
        "validation_issues": issues,
        "disclaimer": "Extracted training data for underwriter assistance; not a credit decision.",
    }


def _write_application_record(settings: Settings, record: dict[str, Any]) -> Path:
    folder = settings.application_data_root / record["application_id"]
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "application.json"
    temporary = output.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(output)
    return output


def _archive_source(settings: Settings, application_id: str, path: Path, sha256: str) -> None:
    archive = settings.source_archive_root / "applications" / application_id
    archive.mkdir(parents=True, exist_ok=True)
    target = archive / f"{sha256}.pdf"
    if target.exists() and _sha256(target) == sha256:
        return
    legacy_target = archive / sha256 / path.name
    if legacy_target.exists() and _sha256(legacy_target) == sha256:
        return
    shutil.copy2(path, target)


def _field_fingerprint_key(settings: Settings) -> bytes:
    key_path = settings.manifest_path.with_name(
        f"{settings.manifest_path.stem}.fingerprint.key"
    )
    if key_path.exists():
        key = key_path.read_bytes()
        if len(key) != 32:
            raise ValueError(f"Invalid field fingerprint key: {key_path}")
        return key

    key_path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    try:
        descriptor = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        existing_key = key_path.read_bytes()
        if len(existing_key) != 32:
            raise ValueError(f"Invalid field fingerprint key: {key_path}")
        return existing_key
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(key)
    return key


def _redact_fields(
    fields: dict[str, Any], fingerprint_key: bytes | None = None
) -> dict[str, Any]:
    redacted = json.loads(json.dumps(fields, ensure_ascii=False))
    for key in ("gstin", "pan", "aadhaar", "aadhaar_number", "account_number"):
        field = redacted.get(key)
        if field and isinstance(field.get("value"), str):
            value = field["value"]
            if (
                key == "gstin"
                and fingerprint_key
                and not field.get("comparison_fingerprint")
            ):
                canonical_value = value.strip().upper().encode("utf-8")
                field["comparison_fingerprint"] = hmac.new(
                    fingerprint_key, canonical_value, hashlib.sha256
                ).hexdigest()
            field["value"] = f"***********{value[-4:]}" if len(value) >= 4 else "****"
            field["normalized_value"] = field["value"]
            field["status"] = "masked"
    return redacted


def ingest(
    settings: Settings,
    *,
    application_id: str | None = None,
    incremental: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    if bool(application_id) == bool(incremental):
        raise ValueError("Choose exactly one of --application-id or --incremental.")
    if settings.enable_application_rag and not settings.allow_external_application_embeddings:
        raise PermissionError(
            "Application evidence is sent to OpenAI for embeddings. "
            "Set ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS=true only after approval."
        )
    if not settings.applications_root.is_dir():
        raise FileNotFoundError(f"Applications root does not exist: {settings.applications_root}")
    manifest = None if dry_run else Manifest(settings.manifest_path)
    fingerprint_key = _field_fingerprint_key(settings) if manifest else None
    if manifest:
        run_id = manifest.start_run("incremental" if incremental else "application")
    else:
        run_id = "dry-run"

    folders = discover_application_folders(settings.applications_root)
    if application_id and manifest:
        folder_name = manifest.application_folder(application_id)
        if folder_name is None:
            matching = next((p.name for p in folders if p.name == application_id), None)
            if matching:
                folder_name = matching
        if folder_name is None:
            raise ValueError(
                f"Unknown application ID/folder '{application_id}'. "
                "Run incremental discovery first or use a registered ID."
            )
        folders = [settings.applications_root / folder_name]
    elif application_id and dry_run:
        folder = next((p for p in folders if p.name == application_id), None)
        if folder is None:
            raise ValueError(f"Dry-run cannot resolve unregistered application ID: {application_id}")
        folders = [folder]

    summary: dict[str, Any] = {
        "run_id": run_id,
        "mode": "incremental" if incremental else "application",
        "dry_run": dry_run,
        "applications": 0,
        "discovered": 0,
        "processed": 0,
        "unchanged": 0,
        "review_required": 0,
        "documents_review_required": 0,
        "applications_review_required": 0,
        "failed": 0,
        "embedding_failures": 0,
        "errors": [],
        "application_results": [],
    }
    for folder in folders:
        app_id = (
            manifest.resolve_application(folder.name)
            if manifest
            else hashlib.sha256(folder.name.casefold().encode("utf-8")).hexdigest()[:32]
        )
        summary["applications"] += 1
        documents: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for path in discover_documents(folder):
            summary["discovered"] += 1
            relative = path.relative_to(settings.applications_root).as_posix()
            source_key = relative
            fingerprint = ""
            try:
                fingerprint = _sha256(path)
                known = manifest.known_file(source_key) if manifest else None
                known_record = (
                    json.loads(known["extracted_json"] or "{}") if known else {}
                )
                if (
                    known
                    and known["sha256"] == fingerprint
                    and known["status"] in {"processed", "unchanged"}
                    and known_record.get("parser_version") == PARSER_VERSION
                ):
                    if not dry_run:
                        _archive_source(settings, app_id, path, fingerprint)
                    cached = _read_known(known)
                    if settings.enable_application_rag and not cached.get("pages"):
                        pages, warnings = extract_pdf_pages(
                            path, ocr_enabled=settings.ocr_enabled, ocr_lang=settings.ocr_lang
                        )
                        cached["pages"] = [
                            {
                                "page_number": page.page_number,
                                "text": _mask_pii(page.text),
                            }
                            for page in pages
                        ]
                        cached["warnings"] = warnings
                    documents.append(cached)
                    summary["unchanged"] += 1
                    if manifest:
                        manifest.mark_unchanged(source_key)
                    continue
                if not dry_run:
                    _archive_source(settings, app_id, path, fingerprint)
                pages, warnings = extract_pdf_pages(
                    path, ocr_enabled=settings.ocr_enabled, ocr_lang=settings.ocr_lang
                )
                text = "\n".join(page.text for page in pages)
                kind = classify_document(path, text)
                fields = extract_document_fields(path, kind, pages)
                if kind == "unknown":
                    warnings.append("Document type could not be classified.")
                if not fields:
                    warnings.append("No structured fields were extracted.")
                item = serializable_document(
                    ExtractedDocument(
                        source_path=relative,
                        sha256=fingerprint,
                        document_type=kind,
                        pages=pages,
                        fields=fields,
                        warnings=warnings,
                    )
                )
                item["source_file"] = path.name
                item["status"] = "processed"
                documents.append(item)
                if warnings:
                    summary["documents_review_required"] += 1
                if manifest:
                    manifest.record_file(
                        {
                            "source_path": source_key,
                            "application_id": app_id,
                            "sha256": fingerprint,
                            "status": "processed",
                            "document_type": kind,
                            "page_count": len(pages),
                            "extracted": {
                                "source_file": path.name,
                                "source_path": relative,
                                "sha256": fingerprint,
                                "document_type": kind,
                                "fields": _redact_fields(fields, fingerprint_key),
                                "parser_version": PARSER_VERSION,
                                **(
                                    {
                                        "pages": [
                                            {
                                                "page_number": page.page_number,
                                                "text": _mask_pii(page.text),
                                            }
                                            for page in pages
                                        ]
                                    }
                                    if settings.enable_application_rag
                                    else {}
                                ),
                            },
                            "warnings": warnings,
                        }
                    )
                summary["processed"] += 1
            except Exception as exc:
                # Persist the failure and continue so one damaged PDF does not hide other outcomes.
                error = {"file": relative, "error": str(exc)}
                errors.append(error)
                summary["errors"].append({"application": folder.name, **error})
                summary["failed"] += 1
                if manifest:
                    manifest.record_file(
                        {
                            "source_path": source_key,
                            "application_id": app_id,
                            "sha256": fingerprint,
                            "status": "failed",
                            "error": str(exc),
                        }
                    )
        if manifest:
            present_paths = {
                path.relative_to(settings.applications_root).as_posix()
                for path in discover_documents(folder)
            }
            summary.setdefault("source_files_missing", 0)
            summary["source_files_missing"] += manifest.mark_missing_files(
                app_id, present_paths
            )
        issues = validate_application(documents, errors)
        app_record = _application_record(app_id, folder.name, documents, issues)
        embedding_status = (
            "not_run_dry_run"
            if settings.enable_application_rag and dry_run
            else "disabled"
        )
        if settings.enable_application_rag and not dry_run:
            from policy_rag.rag.index import index_application_documents

            try:
                embedding_status = "completed"
                index_application_documents(settings, app_id, documents)
            except APIConnectionError:
                embedding_status = "failed"
                message = (
                    "OpenAI embedding request could not connect. Check network access, "
                    "firewall/proxy settings, DNS, and TLS certificates, then rerun this "
                    "application command. Successfully upserted chunks use stable IDs."
                )
                summary["embedding_failures"] += 1
                summary["errors"].append(
                    {
                        "application": folder.name,
                        "stage": "application_embedding",
                        "error_type": "APIConnectionError",
                        "error": message,
                    }
                )
                if manifest:
                    manifest.record_audit(
                        "application_embedding_failed",
                        {
                            "run_id": run_id,
                            "error_type": "APIConnectionError",
                            "message": message,
                        },
                        app_id,
                    )
        app_record["application_embedding_status"] = embedding_status
        if not dry_run:
            for document in app_record["documents"]:
                if settings.enable_application_rag:
                    document["pages"] = [
                        {
                            "page_number": page["page_number"],
                            "text": _mask_pii(page["text"]),
                        }
                        for page in document["pages"]
                    ]
                else:
                    document.pop("pages", None)
                document["fields"] = _redact_fields(
                    document["fields"], fingerprint_key
                )
            output_path = _write_application_record(settings, app_record)
            app_record["output_path"] = str(output_path)
        if issues:
            summary["applications_review_required"] += 1
        summary["application_results"].append(
            {
                "application_id": app_id,
                "folder_name": folder.name,
                "documents": len(documents),
                "review_issues": len(issues),
                "embedding_status": embedding_status,
            }
        )
        summary["review_required"] = (
            summary["documents_review_required"] + summary["applications_review_required"]
        )
        if manifest:
            manifest.record_audit(
                "application_ingestion_completed",
                {
                    "run_id": run_id,
                    "folder_name": folder.name,
                    "document_count": len(documents),
                    "issue_count": len(issues),
                    "failed_count": len(errors),
                },
                app_id,
            )
    if manifest:
        manifest.complete_run(run_id, summary)
    return summary


def _mask_pii(text: str) -> str:
    text = re.sub(r"\b\d{4}\s?\d{4}\s?\d{4}\b", "[MASKED_ID]", text)
    text = re.sub(r"\b[A-Z]{5}\d{4}[A-Z]\b", "[MASKED_PAN]", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\b\d{2}[A-Z]{5}\d{4}[A-Z]\d[A-Z0-9]\b",
        "[MASKED_GSTIN]",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"(?i)(account number\s*:\s*)[0-9Xx* -]{6,}",
        r"\1[MASKED_ACCOUNT]",
        text,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ingest SME loan application PDFs.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--application-id", help="Registered application ID or folder alias.")
    group.add_argument("--incremental", action="store_true", help="Scan all folders for new/changed PDFs.")
    parser.add_argument("--applications-root", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.from_env()
    if args.applications_root:
        settings = Settings(**{**settings.__dict__, "applications_root": args.applications_root.resolve()})
    try:
        summary = ingest(
            settings,
            application_id=args.application_id,
            incremental=args.incremental,
            dry_run=args.dry_run,
        )
    except (ValueError, FileNotFoundError, PermissionError, OSError, RuntimeError) as exc:
        print(f"Ingestion failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if summary["failed"] or summary["embedding_failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
