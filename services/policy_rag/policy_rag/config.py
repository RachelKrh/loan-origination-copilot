from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _path_from_env(name: str, default: str) -> Path:
    value = Path(os.getenv(name, default)).expanduser()
    return value if value.is_absolute() else PROJECT_ROOT / value


@dataclass(frozen=True)
class Settings:
    applications_root: Path
    policy_root: Path
    application_data_root: Path
    source_archive_root: Path
    manifest_path: Path
    chroma_persist_directory: Path
    policy_collection: str
    application_collection: str
    enable_application_rag: bool
    allow_external_application_embeddings: bool
    openai_api_key: str | None
    openai_chat_model: str
    rag_max_distance: float
    ocr_enabled: bool
    ocr_lang: str

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(PROJECT_ROOT / ".env")
        try:
            max_distance = float(os.getenv("RAG_MAX_DISTANCE", "0.75"))
        except ValueError as exc:
            raise ValueError("RAG_MAX_DISTANCE must be a number") from exc
        if not 0 <= max_distance <= 2:
            raise ValueError("RAG_MAX_DISTANCE must be between 0 and 2")
        return cls(
            applications_root=_path_from_env("APPLICATIONS_ROOT", "loan_applications"),
            policy_root=_path_from_env("POLICY_ROOT", "knowledge/data"),
            application_data_root=_path_from_env(
                "APPLICATION_DATA_ROOT", "runtime/application_data"
            ),
            source_archive_root=_path_from_env(
                "SOURCE_ARCHIVE_ROOT", "runtime/source_archive"
            ),
            manifest_path=_path_from_env("MANIFEST_PATH", "runtime/manifest.sqlite3"),
            chroma_persist_directory=_path_from_env(
                "CHROMA_PERSIST_DIRECTORY", "runtime/chroma"
            ),
            policy_collection=os.getenv("POLICY_COLLECTION", "banking_sme_policy"),
            application_collection=os.getenv(
                "APPLICATION_COLLECTION", "banking_sme_application_evidence"
            ),
            enable_application_rag=os.getenv(
                "ENABLE_APPLICATION_RAG", "false"
            ).strip().lower()
            in {"1", "true", "yes"},
            allow_external_application_embeddings=os.getenv(
                "ALLOW_EXTERNAL_APPLICATION_EMBEDDINGS", "false"
            ).strip().lower()
            in {"1", "true", "yes"},
            openai_api_key=os.getenv("OPENAI_API_KEY") or None,
            openai_chat_model=os.getenv("OPENAI_CHAT_MODEL", "gpt-4o-mini"),
            rag_max_distance=max_distance,
            ocr_enabled=os.getenv("OCR_ENABLED", "false").strip().lower()
            in {"1", "true", "yes"},
            ocr_lang=os.getenv("OCR_LANG", "eng"),
        )
