from __future__ import annotations

import hashlib
import argparse
import json
import sys
from pathlib import Path
from typing import Any

from policy_rag.config import Settings
from policy_rag.ingestion.manifest import Manifest
from policy_rag.rag.index import EMBEDDING_VERSION, _collection


def application_filter(application_id: str) -> dict[str, Any]:
    if not application_id or not application_id.strip():
        raise ValueError("An authorized application_id is required.")
    return {"$and": [{"application_id": application_id}, {"active": True}]}


def retrieve_policy(
    settings: Settings,
    question: str,
    top_k: int = 5,
    filters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if not question.strip():
        raise ValueError("Question must not be empty.")
    if top_k < 1:
        raise ValueError("top_k must be positive.")
    collection = _collection(settings, settings.policy_collection)
    count = collection.count()
    if count == 0:
        return []
    where: dict[str, Any] = {"active": True}
    if filters:
        where = {"$and": [where, filters]}
    results = collection.query(
        query_texts=[question],
        n_results=min(top_k, count),
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    documents = (results.get("documents") or [[]])[0]
    metadatas = (results.get("metadatas") or [[]])[0]
    distances = (results.get("distances") or [[]])[0]
    hits = []
    for index, (text, metadata, distance) in enumerate(
        zip(documents, metadatas, distances)
    ):
        if text is None or metadata is None or distance is None:
            continue
        if float(distance) > settings.rag_max_distance:
            continue
        hits.append(
            {
                "text": text,
                "distance": float(distance),
                "citation": {
                    "source_title": metadata.get("source_title"),
                    "source_path": metadata.get("source_path"),
                    "source_status": metadata.get("source_status"),
                    "chapter": metadata.get("chapter"),
                    "section_or_clause": metadata.get("section_or_clause"),
                    "page_start": metadata.get("page_start"),
                    "page_end": metadata.get("page_end"),
                    "chunk_id": results["ids"][0][index],
                },
            }
        )
    _audit(settings, "policy_retrieval", question, hits, collection_name=collection.name)
    return hits


def retrieve_application_evidence(
    settings: Settings, application_id: str, question: str, top_k: int = 5
) -> list[dict[str, Any]]:
    if not settings.enable_application_rag:
        raise PermissionError("Application evidence retrieval is disabled by configuration.")
    if not settings.allow_external_application_embeddings:
        raise PermissionError(
            "Application evidence queries are sent to OpenAI for embeddings. "
            "Set ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS=true only after approval."
        )
    if not question.strip():
        raise ValueError("Question must not be empty.")
    if top_k < 1:
        raise ValueError("top_k must be positive.")
    where = application_filter(application_id)
    collection = _collection(settings, settings.application_collection)
    count = len(collection.get(where=where, include=[])["ids"])
    if count == 0:
        return []
    results = collection.query(
        query_texts=[question],
        n_results=min(top_k, count),
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    documents = (results.get("documents") or [[]])[0]
    metadatas = (results.get("metadatas") or [[]])[0]
    distances = (results.get("distances") or [[]])[0]
    hits = []
    for index, (text, metadata, distance) in enumerate(
        zip(documents, metadatas, distances)
    ):
        if text is None or metadata is None or distance is None:
            continue
        if float(distance) > settings.rag_max_distance:
            continue
        hits.append(
            {
                "text": text,
                "distance": float(distance),
                "citation": {
                    "source_file": metadata.get("source_file"),
                    "source_path": metadata.get("source_path"),
                    "document_type": metadata.get("document_type"),
                    "page_start": metadata.get("page_start"),
                    "page_end": metadata.get("page_end"),
                    "chunk_id": results["ids"][0][index],
                },
            }
        )
    _audit(
        settings,
        "application_retrieval",
        question,
        hits,
        application_id,
        collection.name,
    )
    return hits


def _audit(
    settings: Settings,
    event_type: str,
    question: str,
    hits: list[dict[str, Any]],
    application_id: str | None = None,
    collection_name: str | None = None,
) -> None:
    if not settings.manifest_path.exists():
        return
    query_hash = hashlib.sha256(question.encode("utf-8")).hexdigest()
    Manifest(settings.manifest_path).record_audit(
        event_type,
        {
            "question_sha256": query_hash,
            "collection": collection_name
            or (
                settings.application_collection
                if event_type == "application_retrieval"
                else settings.policy_collection
            ),
            "embedding_version": EMBEDDING_VERSION,
            "result_count": len(hits),
            "citations": [hit["citation"] for hit in hits],
        },
        application_id,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retrieve cited policy evidence.")
    parser.add_argument("question")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--application-id", help="Optional ID for isolated application evidence.")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    try:
        if args.application_id:
            hits = retrieve_application_evidence(
                settings, args.application_id, args.question, args.top_k
            )
        else:
            hits = retrieve_policy(settings, args.question, args.top_k)
        from policy_rag.rag.answer import answer_with_evidence

        answer = answer_with_evidence(
            settings,
            args.question,
            hits,
            allow_external_generation=not bool(args.application_id),
        )
    except (ValueError, PermissionError, RuntimeError) as exc:
        print(f"Retrieval failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(answer, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
