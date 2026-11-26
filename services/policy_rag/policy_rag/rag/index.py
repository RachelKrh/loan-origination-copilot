from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import chromadb
from chromadb.errors import NotFoundError

from policy_rag.config import Settings
from policy_rag.ingestion.discover import discover_documents
from policy_rag.ingestion.manifest import Manifest
from policy_rag.ingestion.pdf_extract import extract_pdf_pages
from policy_rag.rag.chunker import chunk_pages
from policy_rag.rag.embeddings import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    default_embedding_function,
)

POLICY_PDF_SUFFIXES = {".pdf"}
EMBEDDING_VERSION = f"openai:{EMBEDDING_MODEL}:{EMBEDDING_DIMENSIONS}"
VERSIONED_COLLECTION_SUFFIX = "_te3s"
EMBEDDING_UPSERT_BATCH_SIZE = 50


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _collection(settings: Settings, name: str):
    settings.chroma_persist_directory.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(settings.chroma_persist_directory))
    metadata = {
        "hnsw:space": "cosine",
        "embedding_model": EMBEDDING_MODEL,
        "embedding_version": EMBEDDING_VERSION,
        "embedding_dimensions": EMBEDDING_DIMENSIONS,
    }
    embedding_function = default_embedding_function(settings.openai_api_key)
    try:
        existing = client.get_collection(name=name)
    except NotFoundError:
        return client.create_collection(
            name=name,
            embedding_function=embedding_function,
            metadata=metadata,
        )

    existing_version = (existing.metadata or {}).get("embedding_version")
    if existing_version != EMBEDDING_VERSION:
        name = f"{name[: 63 - len(VERSIONED_COLLECTION_SUFFIX)]}{VERSIONED_COLLECTION_SUFFIX}"
        try:
            existing = client.get_collection(name=name)
        except NotFoundError:
            return client.create_collection(
                name=name,
                embedding_function=embedding_function,
                metadata=metadata,
            )
        existing_version = (existing.metadata or {}).get("embedding_version")
    if existing.count() == 0:
        client.delete_collection(name)
        return client.create_collection(
            name=name,
            embedding_function=embedding_function,
            metadata=metadata,
        )
    if existing_version != EMBEDDING_VERSION:
        raise ValueError(
            f"Collection {name} uses embedding version {existing_version or 'unknown'}; "
            f"expected {EMBEDDING_VERSION}. Choose a new collection name."
        )
    return client.get_collection(
        name=name, embedding_function=embedding_function
    )


def _source_status(text: str) -> str:
    if "not an official publication" in text.lower() or "synthetic training manual" in text.lower():
        return "synthetic_training_only"
    return "pending_governance_review"


def _chunks_for_pdf(
    settings: Settings, path: Path, relative_path: str, source_id: str
) -> tuple[list[dict[str, Any]], str]:
    pages, warnings = extract_pdf_pages(
        path, ocr_enabled=settings.ocr_enabled, ocr_lang=settings.ocr_lang
    )
    all_text = "\n".join(page.text for page in pages)
    chunks = chunk_pages([(page.page_number, page.text) for page in pages])
    digest = _sha256(path)
    status = _source_status(all_text)
    records = []
    for chunk in chunks:
        chunk_hash = hashlib.sha256(chunk.text.encode("utf-8")).hexdigest()
        chunk_id = hashlib.sha256(
            f"{source_id}:{digest}:{chunk.chunk_index}".encode("utf-8")
        ).hexdigest()
        records.append(
            {
                "id": chunk_id,
                "text": chunk.text,
                "metadata": {
                    "source_id": source_id,
                    "source_path": relative_path,
                    "source_title": path.stem,
                    "source_status": status,
                    "source_version": digest,
                    "document_type": "policy",
                    "chapter": chunk.chapter,
                    "section_or_clause": chunk.section_or_clause,
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "chunk_index": chunk.chunk_index,
                    "content_hash": chunk_hash,
                    "parser_version": "pypdf-page-text-v1",
                    "embedding_model": EMBEDDING_MODEL,
                    "active": True,
                },
            }
        )
    if warnings and not records:
        raise ValueError(f"No indexable text in policy PDF {path}: {'; '.join(warnings)}")
    return records, status


def _upsert_source(collection, source_id: str, records: list[dict[str, Any]]) -> None:
    old = collection.get(where={"source_id": source_id}, include=["metadatas"])
    old_ids = set(old.get("ids", []))
    for start in range(0, len(records), EMBEDDING_UPSERT_BATCH_SIZE):
        batch = records[start : start + EMBEDDING_UPSERT_BATCH_SIZE]
        collection.upsert(
            ids=[record["id"] for record in batch],
            documents=[record["text"] for record in batch],
            metadatas=[record["metadata"] for record in batch],
        )
    active_ids = {record["id"] for record in records}
    stale = list(old_ids - active_ids)
    if stale:
        collection.delete(ids=stale)


def index_policy(settings: Settings, policy_root: Path | None = None) -> dict[str, Any]:
    root = policy_root or settings.policy_root
    if not root.is_dir():
        raise FileNotFoundError(f"Policy root does not exist: {root}")
    paths = sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in POLICY_PDF_SUFFIXES
    )
    if not paths:
        raise FileNotFoundError(f"No PDF policy sources found under {root}")
    collection = _collection(settings, settings.policy_collection)
    summary: dict[str, Any] = {
        "collection": collection.name,
        "embedding_model": EMBEDDING_MODEL,
        "embedding_dimensions": EMBEDDING_DIMENSIONS,
        "files": 0,
        "chunks_upserted": 0,
        "sources": [],
        "errors": [],
    }
    for path in paths:
        relative = path.relative_to(root).as_posix()
        source_id = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24]
        try:
            digest = _sha256(path)
            archive = settings.source_archive_root / "policy" / source_id
            archive.mkdir(parents=True, exist_ok=True)
            archived_pdf = archive / f"{digest}.pdf"
            if not (
                archived_pdf.exists() and _sha256(archived_pdf) == digest
            ):
                legacy_pdf = archive / digest / path.name
                if not (legacy_pdf.exists() and _sha256(legacy_pdf) == digest):
                    shutil.copy2(path, archived_pdf)
            records, status = _chunks_for_pdf(settings, path, relative, source_id)
            _upsert_source(collection, source_id, records)
            summary["files"] += 1
            summary["chunks_upserted"] += len(records)
            summary["sources"].append(
                {"path": relative, "status": status, "chunks": len(records)}
            )
        except Exception as exc:
            summary["errors"].append({"path": relative, "error": str(exc)})
    if summary["files"] == 0:
        raise RuntimeError(f"No policy PDFs were indexed: {summary['errors']}")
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
    text = re.sub(r"(?i)(account number\s*:\s*)[0-9Xx* -]{6,}", r"\1[MASKED_ACCOUNT]", text)
    return text


def index_application_documents(
    settings: Settings, application_id: str, documents: list[dict[str, Any]]
) -> dict[str, Any]:
    if not settings.enable_application_rag:
        raise PermissionError("Application evidence indexing is disabled by configuration.")
    if not settings.allow_external_application_embeddings:
        raise PermissionError(
            "Application evidence is sent to OpenAI for embeddings. "
            "Set ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS=true only after approval."
        )
    collection = _collection(settings, settings.application_collection)
    indexed = 0
    grouped: dict[str, list[dict[str, Any]]] = {}
    for document in documents:
        source_id = hashlib.sha256(document["source_path"].encode("utf-8")).hexdigest()[:24]
        pages = [(page["page_number"], _mask_pii(page["text"])) for page in document["pages"]]
        chunks = chunk_pages(pages, chunk_words=350, overlap_words=60)
        records = []
        for chunk in chunks:
            chunk_id = hashlib.sha256(
                f"{application_id}:{document['sha256']}:{chunk.chunk_index}".encode("utf-8")
            ).hexdigest()
            records.append(
                {
                    "id": chunk_id,
                    "text": chunk.text,
                    "metadata": {
                        "application_id": application_id,
                        "source_id": source_id,
                        "source_path": document["source_path"],
                        "source_file": document["source_file"],
                        "document_type": document["document_type"],
                        "source_version": document["sha256"],
                        "page_start": chunk.page_start,
                        "page_end": chunk.page_end,
                        "chunk_index": chunk.chunk_index,
                        "active": True,
                    },
                }
            )
        grouped[source_id] = records
    for source_id, records in grouped.items():
        _upsert_source(collection, source_id, records)
        indexed += len(records)
    app_records = collection.get(
        where={"application_id": application_id}, include=["metadatas"]
    )
    active_sources = set(grouped)
    stale_ids = [
        record_id
        for record_id, metadata in zip(app_records["ids"], app_records["metadatas"] or [])
        if metadata.get("source_id") not in active_sources
    ]
    if stale_ids:
        collection.delete(ids=stale_ids)
    return {
        "collection": collection.name,
        "embedding_model": EMBEDDING_MODEL,
        "embedding_dimensions": EMBEDDING_DIMENSIONS,
        "chunks_upserted": indexed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build/update ChromaDB indexes.")
    parser.add_argument("--source", choices=("policy", "applications"), required=True)
    parser.add_argument("--application-id")
    parser.add_argument("--policy-root", type=Path)
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    try:
        if args.source == "policy":
            result = index_policy(settings, args.policy_root)
        else:
            if not args.application_id:
                parser.error("--application-id is required for application indexing.")
            if not settings.enable_application_rag:
                raise PermissionError("Set ENABLE_APPLICATION_RAG=true to enable application indexing.")
            manifest = Manifest(settings.manifest_path)
            resolved_id = manifest.application_id_for(args.application_id)
            if resolved_id is None:
                raise ValueError("Unknown application ID; ingest the application before indexing it.")
            data_file = settings.application_data_root / resolved_id / "application.json"
            record = json.loads(data_file.read_text(encoding="utf-8"))
            result = index_application_documents(
                settings, record["application_id"], record["documents"]
            )
    except (ValueError, FileNotFoundError, RuntimeError, PermissionError) as exc:
        print(f"Indexing failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
