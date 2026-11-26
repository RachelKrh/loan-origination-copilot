"""SQLite access for copilot.db.

Demo rule: one writer at a time. Every write goes through write(), which takes a process-wide lock
and starts with BEGIN IMMEDIATE. Reads use their own connection and never block (WAL mode).
Keep write transactions short: never hold one open while calling the LOS or any model.
The RAG / extraction pipeline can import connect() and write() so it follows the same rules.
"""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

SCHEMA_PATH = Path(__file__).parent / "schema.sql"
_write_lock = threading.RLock()


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or config.DB_PATH), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")      # off by default in SQLite
    conn.execute("PRAGMA journal_mode = WAL")     # readers never block the writer
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def read() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write() -> Iterator[sqlite3.Connection]:
    with _write_lock:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


def all_rows(conn: sqlite3.Connection, sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one_row(conn: sqlite3.Connection, sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def add_audit(conn: sqlite3.Connection, app_id: str | None, actor_type: str, actor_name: str, action: str, **cols: Any) -> None:
    """Append one audit event. Call inside write()."""
    names = ["app_id", "actor_type", "actor_name", "action", *cols.keys()]
    conn.execute(
        f"INSERT INTO audit_event ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
        [app_id, actor_type, actor_name, action, *cols.values()],
    )
