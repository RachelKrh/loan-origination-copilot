"""Login and session tokens for the workbench (demo users in config/users.yaml; SSO in production).

Token = base64url(user_id|expiry|hmac). Signed with SESSION_SECRET, checked on every request. Roles:
underwriter (decides), analyst (runs the copilot, uploads, views originals), compliance (read-only, masked).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

from fastapi import Depends, Header, HTTPException

from loan_agents.auth import authenticate, get_user
from loan_agents.common.settings import get_settings

from . import config

CAN_DECIDE = {"underwriter"}
CAN_OPERATE = {"underwriter", "analyst"}          # run the copilot, upload documents, view originals


def _sign(payload: str) -> str:
    return hmac.new(get_settings().session_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]


def issue(user_id: str) -> str:
    payload = f"{user_id}|{int(time.time() + config.SESSION_HOURS * 3600)}"
    return base64.urlsafe_b64encode(f"{payload}|{_sign(payload)}".encode()).decode()


def login(user_id: str, password: str) -> dict | None:
    u = authenticate(user_id, password)
    return me(user_id) if u else None


def me(user_id: str) -> dict:
    u = get_user(user_id) or {}
    return {"user_id": user_id, "name": u.get("name", user_id), "role": u.get("role"),
            "can_decide": u.get("role") in CAN_DECIDE, "can_view_originals": u.get("role") in CAN_OPERATE}


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Sign in required")
    try:
        user_id, exp, sig = base64.urlsafe_b64decode(authorization[7:].encode()).decode().split("|")
    except Exception:  # noqa: BLE001
        raise HTTPException(401, "Invalid session") from None
    if not hmac.compare_digest(sig, _sign(f"{user_id}|{exp}")) or int(exp) < time.time() or not get_user(user_id):
        raise HTTPException(401, "Session expired: sign in again")
    return me(user_id)


def require(roles: set[str], action: str):
    def dep(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, f"Your role ({user['role']}) may not {action}.")
        return user
    return dep
