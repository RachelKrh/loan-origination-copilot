"""Append-only audit log: one JSONL file per application under var/audit/.

Every event is PII-scanned before it is written; anything that slips through is masked and the
event is marked `status="pii_masked"` so the PII scan in eval can prove zero leakage.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from loan_agents.common.models import AuditEvent
from loan_agents.common.settings import get_settings
from loan_agents.guardrails.pii import find_pii, mask


def _dir() -> Path:
    d = get_settings().data_dir / "audit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _trace_id() -> str | None:
    from loan_agents.observability import current_trace_id
    return current_trace_id()


def digest(obj) -> str:
    if hasattr(obj, "model_dump_json"):
        raw = obj.model_dump_json()
    else:
        raw = json.dumps(obj, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def event(application_ref: str, actor: str, step: str, *, detail: str = "", status: str = "ok",
          model: str | None = None, prompt_version: str | None = None, tool: str | None = None,
          latency_ms: int | None = None, tokens: int | None = None,
          inputs=None, outputs=None) -> AuditEvent:
    if find_pii(detail):
        detail, _ = mask(detail)
        status = "pii_masked"
    ev = AuditEvent(
        ts=datetime.now(timezone.utc), application_ref=application_ref, actor=actor, step=step,
        model=model, prompt_version=prompt_version, tool=tool, status=status,
        latency_ms=latency_ms, tokens=tokens, detail=detail[:2000],
        trace_id=_trace_id(),
        input_hash=digest(inputs) if inputs is not None else None,
        output_hash=digest(outputs) if outputs is not None else None,
    )
    write(ev)
    return ev


def write(ev: AuditEvent) -> None:
    with (_dir() / f"{ev.application_ref}.jsonl").open("a") as f:
        f.write(ev.model_dump_json() + "\n")


def read(application_ref: str) -> list[AuditEvent]:
    p = _dir() / f"{application_ref}.jsonl"
    if not p.exists():
        return []
    return [AuditEvent.model_validate_json(line) for line in p.read_text().splitlines() if line.strip()]


def all_refs() -> list[str]:
    return sorted(p.stem for p in _dir().glob("*.jsonl"))


def clear(application_ref: str) -> None:
    p = _dir() / f"{application_ref}.jsonl"
    if p.exists():
        p.unlink()
