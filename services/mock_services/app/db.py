"""In-memory SQLite shared by the three mock services.

One connection, guarded by a lock, because FastAPI runs sync endpoints in a thread pool.
Data is rebuilt from seed.json at start-up and on POST /admin/reset, so every run starts clean.
All data is synthetic. No PAN, Aadhaar or real account numbers are stored: customers are
identified by a tokenised customer_id and accounts by an account token.
"""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SEED_PATH = Path(__file__).parent / "seed.json"


def seed_path() -> Path:
    """MOCK_SEED_PATH overrides the seed (the tests use the 5-application prototype seed)."""
    return Path(os.environ.get("MOCK_SEED_PATH") or SEED_PATH)

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE customers (
  customer_id   TEXT PRIMARY KEY,
  business_name TEXT NOT NULL
);
CREATE TABLE kyc (
  customer_id   TEXT PRIMARY KEY REFERENCES customers(customer_id),
  status        TEXT NOT NULL,
  last_verified TEXT NOT NULL
);
CREATE TABLE bureau_reports (
  customer_id           TEXT PRIMARY KEY REFERENCES customers(customer_id),
  bureau_score          INTEGER NOT NULL,
  report_date           TEXT NOT NULL,
  active_loans          INTEGER NOT NULL,
  enquiries_last_6m     INTEGER NOT NULL,
  delinquencies_last_12m INTEGER NOT NULL,
  max_days_past_due_12m INTEGER NOT NULL
);
CREATE TABLE accounts (
  account_token  TEXT PRIMARY KEY,
  customer_id    TEXT NOT NULL REFERENCES customers(customer_id),
  account_type   TEXT NOT NULL,
  opened_date    TEXT NOT NULL,
  status         TEXT NOT NULL,
  current_balance INTEGER NOT NULL,
  avg_balance_6m  INTEGER NOT NULL,
  avg_balance_12m INTEGER NOT NULL
);
CREATE TABLE applications (
  app_id           TEXT PRIMARY KEY,
  customer_id      TEXT NOT NULL REFERENCES customers(customer_id),
  business_name    TEXT NOT NULL,
  product          TEXT NOT NULL,
  tenor_months     INTEGER NOT NULL,
  requested_amount INTEGER NOT NULL,
  stage            TEXT NOT NULL,
  status           TEXT NOT NULL DEFAULT 'open',
  submitted_at     TEXT NOT NULL
);
CREATE TABLE decisions (
  app_id          TEXT PRIMARY KEY REFERENCES applications(app_id),
  outcome         TEXT NOT NULL,
  rationale       TEXT NOT NULL,
  conditions      TEXT,
  approved_amount INTEGER,
  reason_codes    TEXT NOT NULL,
  decided_by      TEXT NOT NULL,
  approval_token  TEXT NOT NULL,
  decided_at      TEXT NOT NULL
);
CREATE TABLE idempotency (
  key           TEXT PRIMARY KEY,
  request_hash  TEXT NOT NULL,
  response_json TEXT NOT NULL
);
"""


def _load_seed(conn: sqlite3.Connection, seed_path: Path) -> None:
    seed = json.loads(Path(seed_path).read_text(encoding="utf-8"))
    for c in seed["customers"]:
        conn.execute("INSERT INTO customers VALUES (?, ?)", (c["customer_id"], c["business_name"]))
        k = c["kyc"]
        conn.execute("INSERT INTO kyc VALUES (?, ?, ?)", (c["customer_id"], k["status"], k["last_verified"]))
        b = c["bureau"]
        conn.execute(
            "INSERT INTO bureau_reports VALUES (?, ?, ?, ?, ?, ?, ?)",
            (c["customer_id"], b["bureau_score"], b["report_date"], b["active_loans"],
             b["enquiries_last_6m"], b["delinquencies_last_12m"], b["max_days_past_due_12m"]),
        )
        for a in c["accounts"]:
            conn.execute(
                "INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (a["account_token"], c["customer_id"], a["account_type"], a["opened_date"], a["status"],
                 a["current_balance"], a["avg_balance_6m"], a["avg_balance_12m"]),
            )
    for a in seed["applications"]:
        conn.execute(
            "INSERT INTO applications (app_id, customer_id, business_name, product, tenor_months, "
            "requested_amount, stage, status, submitted_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
            (a["app_id"], a["customer_id"], a["business_name"], a["product"], a["tenor_months"],
             a["requested_amount"], a["stage"], a["submitted_at"]),
        )


def reset(seed_path: Path | None = None) -> None:
    """Drop everything and rebuild from the seed file."""
    global _conn
    seed_path = seed_path or globals()["seed_path"]()
    with _lock:
        if _conn is not None:
            _conn.close()
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        _load_seed(conn, seed_path)
        conn.commit()
        _conn = conn


@contextmanager
def tx():
    """Serialised access to the shared connection, committed on success, rolled back on error."""
    with _lock:
        if _conn is None:
            reset()
        try:
            yield _conn
            _conn.commit()
        except Exception:
            _conn.rollback()
            raise
