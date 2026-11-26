"""Minimal role-based authentication for the demo (users in config/users.yaml).
Replace with the bank's IdP/SSO in production; roles stay the same."""
from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache

import yaml

from loan_agents.common.settings import CONFIG_DIR

ROLES = {"underwriter", "analyst", "compliance"}


@lru_cache
def _users() -> dict:
    return yaml.safe_load((CONFIG_DIR / "users.yaml").read_text())["users"]


def get_user(user_id: str) -> dict | None:
    u = _users().get(user_id)
    return {"user_id": user_id, **u} if u else None


def authenticate(user_id: str, password: str) -> dict | None:
    u = get_user(user_id)
    if not u:
        return None
    digest = hashlib.sha256((password or "").encode()).hexdigest()
    return u if hmac.compare_digest(digest, u["password_sha256"]) else None
