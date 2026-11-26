from pathlib import Path
import hashlib
import json

import pytest
import httpx
from openai import APIConnectionError
from chromadb.utils.embedding_functions import register_embedding_function

from policy_rag.config import Settings
from policy_rag.ingestion.classify import classify_document
from policy_rag.ingestion.extract_fields import extract_document_fields
from policy_rag.ingestion.manifest import Manifest
from policy_rag.ingestion.run import _redact_fields, ingest
from policy_rag.ingestion.validate import validate_application
from policy_rag.rag.chunker import chunk_pages
from policy_rag.rag import embeddings as rag_embeddings
from policy_rag.rag.index import (
    EMBEDDING_UPSERT_BATCH_SIZE,
    _collection,
    _upsert_source,
    index_application_documents,
)
from policy_rag.rag.retrieve import application_filter, retrieve_application_evidence
from policy_rag.rag.answer import answer_with_evidence
from policy_rag.schemas.models import PageText


@register_embedding_function
class UnitEmbeddingFunction:
    @staticmethod
    def name() -> str:
        return "unit-test-embedding-v1"

    @staticmethod
    def build_from_config(config: dict) -> "UnitEmbeddingFunction":
        return UnitEmbeddingFunction()

    def get_config(self) -> dict:
        return {}

    def is_legacy(self) -> bool:
        return False

    def default_space(self) -> str:
        return "cosine"

    def supported_spaces(self) -> list[str]:
        return ["cosine"]

    def __call__(self, input: list[str]) -> list[list[float]]:
        return [
            [
                float(hashlib.sha256(text.encode("utf-8")).digest()[index]) / 255
                for index in range(32)
            ]
            for text in input
        ]

    def embed_query(self, input: list[str]) -> list[list[float]]:
        return self(input)


def test_document_classification_uses_content_and_filename():
    assert classify_document(Path("foo.pdf"), "GSTR-3B summary return") == "gst_return"
    assert classify_document(Path("X_ITR_2026.pdf"), "Income Tax Return") == "itr"
    assert classify_document(Path("X_BankStatement.pdf"), "Account Statement") == "bank_statement"


def test_extracts_source_linked_financial_fields_and_masks_account():
    pages = [
        PageText(
            1,
            "Account holder: Example LLP\n"
            "Account number: 12345678901234\n"
            "Statement period: 01-01-2026 to 31-01-2026\n"
            "Opening balance (INR): 10,000.00\n"
            "Closing balance (INR): 12,000.00",
        )
    ]
    fields = extract_document_fields(
        Path("Example_BankStatement_2026-01.pdf"), "bank_statement", pages
    )
    assert fields["opening_balance_inr"]["normalized_value"] == 10000
    assert fields["masked_account_number"]["value"] == "****1234"
    assert fields["statement_start_date"]["page"] == 1
    assert fields["closing_balance_inr"]["source_file"] == "Example_BankStatement_2026-01.pdf"


def test_extracts_gst_turnover_from_multiline_table_row_and_registration_dates():
    pages = [
        PageText(
            1,
            "GSTR-3B - Summary Return\n"
            "Legal name: Example LLP GSTIN: 29ABCDE1234F1Z5\n"
            "Tax period: FY2025-26-Q4 (Jan-Mar 2026) Date of filing: 20-Apr-2026\n"
            "Outward taxable supplies\n4,23,97,090.00\n"
            "Date of incorporation / registration: 14-Jun-2021",
        )
    ]
    gst = extract_document_fields(Path("Example_GSTReturn.pdf"), "gst_return", pages)
    assert gst["reported_turnover_inr"]["normalized_value"] == 42397090
    assert gst["tax_period"]["value"].startswith("FY2025-26-Q4")
    kyc = extract_document_fields(
        Path("Example_KYC_CertificateOfIncorporation.pdf"),
        "kyc",
        [PageText(2, "Date of incorporation / registration: 14-Jun-2021")],
    )
    assert kyc["incorporation_date"]["value"] == "14-Jun-2021"


def test_chunk_pages_keeps_heading_and_page_provenance():
    chunks = chunk_pages(
        [(7, "Chapter 4. Know Your Customer\n\n4.1 Identity checks\n\nVerify the applicant identity.")],
        chunk_words=30,
        overlap_words=5,
    )
    assert chunks
    assert chunks[0].page_start == 7
    assert "Chapter 4" in chunks[0].text
    assert chunks[0].chapter.startswith("Chapter 4")


def test_application_filter_requires_exact_application_scope():
    assert application_filter("app-123") == {
        "$and": [{"application_id": "app-123"}, {"active": True}]
    }
    with pytest.raises(ValueError):
        application_filter("")


def test_default_embedding_function_uses_text_embedding_3_small(monkeypatch):
    observed = {}

    class OpenAIEmbeddingFunctionStub:
        def __init__(self, **kwargs):
            observed.update(kwargs)

    monkeypatch.setattr(
        rag_embeddings, "OpenAIEmbeddingFunction", OpenAIEmbeddingFunctionStub
    )
    embedding_function = rag_embeddings.default_embedding_function("test-key")

    assert isinstance(embedding_function, OpenAIEmbeddingFunctionStub)
    assert observed == {
        "api_key": "test-key",
        "model_name": "text-embedding-3-small",
        "dimensions": 1536,
    }


def test_default_embedding_function_requires_openai_key():
    with pytest.raises(ValueError, match="OPENAI_API_KEY is required"):
        rag_embeddings.default_embedding_function(None)


def test_application_ingestion_requires_external_embedding_opt_in(tmp_path):
    settings = Settings(
        applications_root=tmp_path / "applications",
        policy_root=tmp_path / "policy",
        application_data_root=tmp_path / "app_data",
        source_archive_root=tmp_path / "source_archive",
        manifest_path=tmp_path / "manifest.sqlite3",
        chroma_persist_directory=tmp_path / "chroma",
        policy_collection="policy_test",
        application_collection="application_test",
        enable_application_rag=True,
        allow_external_application_embeddings=False,
        openai_api_key="test-key",
        openai_chat_model="unused",
        rag_max_distance=1.0,
        ocr_enabled=False,
        ocr_lang="eng",
    )

    with pytest.raises(PermissionError, match="sent to OpenAI"):
        ingest(settings, incremental=True)


def test_application_embedding_connection_failure_is_reported_and_run_completes(
    tmp_path, monkeypatch
):
    applications_root = tmp_path / "applications"
    documents_root = applications_root / "Example_Company" / "documents"
    documents_root.mkdir(parents=True)
    (documents_root / "Example_GSTReturn.pdf").write_bytes(b"synthetic pdf fixture")
    settings = Settings(
        applications_root=applications_root,
        policy_root=tmp_path / "policy",
        application_data_root=tmp_path / "app_data",
        source_archive_root=tmp_path / "source_archive",
        manifest_path=tmp_path / "manifest.sqlite3",
        chroma_persist_directory=tmp_path / "chroma",
        policy_collection="policy_test",
        application_collection="application_test",
        enable_application_rag=True,
        allow_external_application_embeddings=True,
        openai_api_key="test-key",
        openai_chat_model="unused",
        rag_max_distance=1.0,
        ocr_enabled=False,
        ocr_lang="eng",
    )
    monkeypatch.setattr(
        "policy_rag.ingestion.run.extract_pdf_pages",
        lambda *args, **kwargs: ([PageText(1, "GSTR-3B summary return")], []),
    )

    def fail_index(*args, **kwargs):
        raise APIConnectionError(
            request=httpx.Request("POST", "https://api.openai.com/v1/embeddings")
        )

    monkeypatch.setattr("policy_rag.rag.index.index_application_documents", fail_index)

    summary = ingest(settings, application_id="Example_Company")

    assert summary["embedding_failures"] == 1
    assert summary["failed"] == 0
    assert summary["errors"][0]["error_type"] == "APIConnectionError"
    result = summary["application_results"][0]
    assert result["embedding_status"] == "failed"
    application_id = result["application_id"]
    output = json.loads(
        (settings.application_data_root / application_id / "application.json").read_text(
            encoding="utf-8"
        )
    )
    assert output["application_embedding_status"] == "failed"
    manifest = Manifest(settings.manifest_path)
    with manifest.connect() as connection:
        run = connection.execute(
            "SELECT completed_at FROM runs WHERE run_id = ?", (summary["run_id"],)
        ).fetchone()
        event = connection.execute(
            "SELECT event_type FROM audit_events WHERE application_id = ?",
            (application_id,),
        ).fetchone()
    assert run["completed_at"]
    assert event["event_type"] == "application_embedding_failed"


def test_manifest_keeps_file_versions_and_marks_unchanged(tmp_path):
    manifest = Manifest(tmp_path / "manifest.sqlite3")
    base = {
        "source_path": "Applicant/bank.pdf",
        "application_id": "app-123",
        "status": "processed",
        "document_type": "bank_statement",
        "page_count": 1,
        "extracted": {"parser_version": "test"},
    }
    manifest.record_file({**base, "sha256": "version-1"})
    manifest.record_file({**base, "sha256": "version-2"})
    manifest.mark_unchanged("Applicant/bank.pdf")

    with manifest.connect() as connection:
        versions = connection.execute(
            "SELECT sha256 FROM file_versions WHERE source_path = ? ORDER BY sha256",
            ("Applicant/bank.pdf",),
        ).fetchall()
        current = connection.execute(
            "SELECT sha256, status FROM files WHERE source_path = ?",
            ("Applicant/bank.pdf",),
        ).fetchone()

    assert [row["sha256"] for row in versions] == ["version-1", "version-2"]
    assert current["sha256"] == "version-2"
    assert current["status"] == "unchanged"


def test_masked_gstin_retains_safe_comparison_signal():
    fingerprint_key = b"f" * 32
    documents = []
    for source_file, gstin in (
        ("registration.pdf", "29ABCDE1234F1Z5"),
        ("return.pdf", "29ABCDE1234F1Z6"),
    ):
        documents.append(
            {
                "document_type": "kyc",
                "source_file": source_file,
                "fields": _redact_fields(
                    {"gstin": {"value": gstin}}, fingerprint_key
                ),
            }
        )

    issues = validate_application(documents, [])

    assert documents[0]["fields"]["gstin"]["value"] == "***********F1Z5"
    assert "29ABCDE1234F1Z5" not in str(documents)
    assert "GSTIN_MISMATCH" in {issue["code"] for issue in issues}


def test_application_retrieval_isolated_and_masks_identifiers(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "policy_rag.rag.index.default_embedding_function",
        lambda api_key: UnitEmbeddingFunction(),
    )
    settings = Settings(
        applications_root=tmp_path / "applications",
        policy_root=tmp_path / "policy",
        application_data_root=tmp_path / "app_data",
        source_archive_root=tmp_path / "source_archive",
        manifest_path=tmp_path / "manifest.sqlite3",
        chroma_persist_directory=tmp_path / "chroma",
        policy_collection="policy_test",
        application_collection="application_test",
        enable_application_rag=True,
        allow_external_application_embeddings=True,
        openai_api_key=None,
        openai_chat_model="unused",
        rag_max_distance=2.0,
        ocr_enabled=False,
        ocr_lang="eng",
    )
    for application_id, company, account in (
        ("app-a", "Alpha applicant", "12345678901234"),
        ("app-b", "Beta applicant", "98765432109876"),
    ):
        index_application_documents(
            settings,
            application_id,
            [
                {
                    "source_path": f"{company}/documents/bank.pdf",
                    "source_file": "bank.pdf",
                    "sha256": application_id,
                    "document_type": "bank_statement",
                    "pages": [
                        {
                            "page_number": 1,
                            "text": f"{company} account number: {account} has working capital receipts",
                        }
                    ],
                }
            ],
        )
    hits = retrieve_application_evidence(
        settings, "app-a", "working capital receipts", top_k=5
    )
    assert hits
    assert all("Alpha applicant" in hit["text"] for hit in hits)
    assert all("Beta applicant" not in hit["text"] for hit in hits)
    assert all("12345678901234" not in hit["text"] for hit in hits)


def test_old_collection_uses_new_versioned_collection(tmp_path, monkeypatch):
    import chromadb

    monkeypatch.setattr(
        "policy_rag.rag.index.default_embedding_function",
        lambda api_key: UnitEmbeddingFunction(),
    )
    settings = Settings(
        applications_root=tmp_path / "applications",
        policy_root=tmp_path / "policy",
        application_data_root=tmp_path / "app_data",
        source_archive_root=tmp_path / "source_archive",
        manifest_path=tmp_path / "manifest.sqlite3",
        chroma_persist_directory=tmp_path / "chroma",
        policy_collection="policy_test",
        application_collection="application_test",
        enable_application_rag=False,
        allow_external_application_embeddings=False,
        openai_api_key="test-key",
        openai_chat_model="unused",
        rag_max_distance=1.0,
        ocr_enabled=False,
        ocr_lang="eng",
    )
    client = chromadb.PersistentClient(path=str(settings.chroma_persist_directory))
    client.create_collection(
        name=settings.policy_collection,
        metadata={"embedding_model": "banking-local-hash-v1"},
    )

    collection = _collection(settings, settings.policy_collection)

    assert collection.name == "policy_test_te3s"
    assert collection.metadata["embedding_model"] == "text-embedding-3-small"


def test_upsert_source_batches_records_before_removing_stale_chunks():
    class CollectionStub:
        def __init__(self):
            self.events = []

        def get(self, *, where, include):
            return {"ids": ["stale-chunk"]}

        def upsert(self, *, ids, documents, metadatas):
            self.events.append(("upsert", len(ids)))

        def delete(self, *, ids):
            self.events.append(("delete", ids))

    collection = CollectionStub()
    records = [
        {"id": f"chunk-{index}", "text": "source text", "metadata": {}}
        for index in range(EMBEDDING_UPSERT_BATCH_SIZE * 2 + 3)
    ]

    _upsert_source(collection, "source-1", records)

    assert collection.events == [
        ("upsert", EMBEDDING_UPSERT_BATCH_SIZE),
        ("upsert", EMBEDDING_UPSERT_BATCH_SIZE),
        ("upsert", 3),
        ("delete", ["stale-chunk"]),
    ]


def test_upsert_source_does_not_remove_stale_chunks_if_batch_fails():
    class CollectionStub:
        def __init__(self):
            self.upsert_calls = 0
            self.deleted = False

        def get(self, *, where, include):
            return {"ids": ["stale-chunk"]}

        def upsert(self, *, ids, documents, metadatas):
            self.upsert_calls += 1
            if self.upsert_calls == 2:
                raise RuntimeError("embedding request failed")

        def delete(self, *, ids):
            self.deleted = True

    collection = CollectionStub()
    records = [
        {"id": f"chunk-{index}", "text": "source text", "metadata": {}}
        for index in range(EMBEDDING_UPSERT_BATCH_SIZE + 1)
    ]

    with pytest.raises(RuntimeError, match="embedding request failed"):
        _upsert_source(collection, "source-1", records)

    assert collection.upsert_calls == 2
    assert collection.deleted is False


def test_application_answer_never_uses_external_generation(tmp_path):
    settings = Settings(
        applications_root=tmp_path / "applications",
        policy_root=tmp_path / "policy",
        application_data_root=tmp_path / "app_data",
        source_archive_root=tmp_path / "source_archive",
        manifest_path=tmp_path / "manifest.sqlite3",
        chroma_persist_directory=tmp_path / "chroma",
        policy_collection="policy_test",
        application_collection="application_test",
        enable_application_rag=True,
        allow_external_application_embeddings=False,
        openai_api_key="not-used-in-this-test",
        openai_chat_model="unused",
        rag_max_distance=1.0,
        ocr_enabled=False,
        ocr_lang="eng",
    )
    result = answer_with_evidence(
        settings,
        "application question",
        [
            {
                "text": "Evidence text",
                "citation": {"source_file": "application.pdf", "page_start": 1},
            }
        ],
        allow_external_generation=False,
    )
    assert result["answer_mode"] == "extractive"
