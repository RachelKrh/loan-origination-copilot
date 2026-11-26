from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Manifest:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS applications (
                    application_id TEXT PRIMARY KEY,
                    folder_name TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    mode TEXT NOT NULL,
                    summary_json TEXT
                );
                CREATE TABLE IF NOT EXISTS files (
                    source_path TEXT PRIMARY KEY,
                    application_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    document_type TEXT,
                    page_count INTEGER,
                    extracted_json TEXT,
                    warnings_json TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS files_application_id
                    ON files(application_id);
                CREATE TABLE IF NOT EXISTS file_versions (
                    source_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    application_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    document_type TEXT,
                    page_count INTEGER,
                    extracted_json TEXT,
                    warnings_json TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(source_path, sha256)
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id TEXT PRIMARY KEY,
                    occurred_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    application_id TEXT,
                    details_json TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def resolve_application(self, folder_name: str) -> str:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT application_id FROM applications WHERE folder_name = ?",
                (folder_name,),
            ).fetchone()
            if row:
                return str(row["application_id"])
            application_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO applications(application_id, folder_name, created_at) VALUES (?, ?, ?)",
                (application_id, folder_name, utc_now()),
            )
            return application_id

    def application_folder(self, application_id_or_folder: str) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT folder_name FROM applications
                WHERE application_id = ? OR folder_name = ?
                """,
                (application_id_or_folder, application_id_or_folder),
            ).fetchone()
            return str(row["folder_name"]) if row else None

    def application_id_for(self, application_id_or_folder: str) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT application_id FROM applications
                WHERE application_id = ? OR folder_name = ?
                """,
                (application_id_or_folder, application_id_or_folder),
            ).fetchone()
            return str(row["application_id"]) if row else None

    def known_file(self, source_path: str) -> sqlite3.Row | None:
        with self.connect() as connection:
            return connection.execute(
                "SELECT * FROM files WHERE source_path = ?", (source_path,)
            ).fetchone()

    def record_file(self, record: dict[str, Any]) -> None:
        with self.connect() as connection:
            values = (
                record["source_path"],
                record["sha256"],
                record["application_id"],
                record["status"],
                record.get("document_type"),
                record.get("page_count"),
                json.dumps(record.get("extracted"), ensure_ascii=False),
                json.dumps(record.get("warnings", []), ensure_ascii=False),
                record.get("error"),
                utc_now(),
            )
            connection.execute(
                """
                INSERT INTO file_versions(
                    source_path, sha256, application_id, status, document_type,
                    page_count, extracted_json, warnings_json, error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_path, sha256) DO UPDATE SET
                    status=excluded.status,
                    document_type=excluded.document_type,
                    page_count=excluded.page_count,
                    extracted_json=excluded.extracted_json,
                    warnings_json=excluded.warnings_json,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                values,
            )
            connection.execute(
                """
                INSERT INTO files(
                    source_path, application_id, sha256, status, document_type,
                    page_count, extracted_json, warnings_json, error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_path) DO UPDATE SET
                    application_id=excluded.application_id,
                    sha256=excluded.sha256,
                    status=excluded.status,
                    document_type=excluded.document_type,
                    page_count=excluded.page_count,
                    extracted_json=excluded.extracted_json,
                    warnings_json=excluded.warnings_json,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                (
                    record["source_path"],
                    record["application_id"],
                    record["sha256"],
                    record["status"],
                    record.get("document_type"),
                    record.get("page_count"),
                    json.dumps(record.get("extracted"), ensure_ascii=False),
                    json.dumps(record.get("warnings", []), ensure_ascii=False),
                    record.get("error"),
                    utc_now(),
                ),
            )

    def mark_unchanged(self, source_path: str) -> None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM files WHERE source_path = ?", (source_path,)
            ).fetchone()
            connection.execute(
                "UPDATE files SET status = 'unchanged', updated_at = ? WHERE source_path = ?",
                (utc_now(), source_path),
            )
            if row:
                connection.execute(
                    """
                    INSERT INTO file_versions(
                        source_path, sha256, application_id, status, document_type,
                        page_count, extracted_json, warnings_json, error, updated_at
                    ) VALUES (?, ?, ?, 'processed', ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_path, sha256) DO UPDATE SET
                        status='processed',
                        document_type=excluded.document_type,
                        page_count=excluded.page_count,
                        extracted_json=excluded.extracted_json,
                        warnings_json=excluded.warnings_json,
                        error=excluded.error,
                        updated_at=excluded.updated_at
                    """,
                    (
                        row["source_path"],
                        row["sha256"],
                        row["application_id"],
                        row["document_type"],
                        row["page_count"],
                        row["extracted_json"],
                        row["warnings_json"],
                        row["error"],
                        utc_now(),
                    ),
                )

    def mark_missing_files(
        self, application_id: str, present_source_paths: set[str]
    ) -> int:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT source_path, sha256 FROM files WHERE application_id = ? AND status != 'missing_source'",
                (application_id,),
            ).fetchall()
            missing = [
                (row["source_path"], row["sha256"])
                for row in rows
                if row["source_path"] not in present_source_paths
            ]
            for source_path, sha256 in missing:
                connection.execute(
                    "UPDATE files SET status = 'missing_source', updated_at = ? WHERE source_path = ?",
                    (utc_now(), source_path),
                )
                connection.execute(
                    "UPDATE file_versions SET status = 'missing_source', updated_at = ? WHERE source_path = ? AND sha256 = ?",
                    (utc_now(), source_path, sha256),
                )
            return len(missing)

    def start_run(self, mode: str) -> str:
        run_id = str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO runs(run_id, started_at, mode) VALUES (?, ?, ?)",
                (run_id, utc_now(), mode),
            )
        return run_id

    def complete_run(self, run_id: str, summary: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE runs SET completed_at = ?, summary_json = ? WHERE run_id = ?",
                (utc_now(), json.dumps(summary), run_id),
            )

    def record_audit(
        self, event_type: str, details: dict[str, Any], application_id: str | None = None
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO audit_events(event_id, occurred_at, event_type, application_id, details_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    utc_now(),
                    event_type,
                    application_id,
                    json.dumps(details, ensure_ascii=False),
                ),
            )
