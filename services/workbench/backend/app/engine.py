"""Bridge between the workbench and the agent workflow (src/loan_agents).

All workflow runs go through ONE background worker thread and a lock, so LangGraph's checkpoint store and
copilot.db have a single writer. After every node the state is projected into copilot.db
(loan_agents.workbench_sync), which is what the screens read while the agents are still running.
"""
from __future__ import annotations

import logging
import queue
import threading
import time

from loan_agents import service, workbench_sync
from loan_agents.documents import store
from loan_agents.tools import enterprise

from . import config

log = logging.getLogger("workbench.engine")
LOCK = threading.RLock()
_jobs: queue.Queue = queue.Queue()
_worker: threading.Thread | None = None


def on_update(ref: str, state: dict, next_node: str | None) -> None:
    workbench_sync.project(ref, state, next_node)


def _loop() -> None:
    while True:
        ref, label, fn = _jobs.get()
        try:
            with LOCK:
                workbench_sync.set_run(ref, "running", f"Running: {label}")
                fn()
        except Exception as e:  # noqa: BLE001 - never kill the worker; show it on the case
            log.exception("job failed for %s", ref)
            workbench_sync.set_run(ref, "needs_human", f"Needs a person: {type(e).__name__}: {str(e)[:200]}")
        finally:
            _jobs.task_done()


def ensure_worker() -> None:
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_loop, name="copilot-worker", daemon=True)
        _worker.start()


def submit(ref: str, label: str, fn) -> None:
    ensure_worker()
    workbench_sync.set_run(ref, "queued", f"Queued: {label}")
    _jobs.put((ref, label, fn))


def start(ref: str) -> None:
    def job():
        workbench_sync.reset_application(ref)
        service.start(ref, on_update=on_update)
    submit(ref, "Intake agent", job)


def submit_documents(ref: str, paths, user_id: str) -> None:
    submit(ref, "Intake agent (new documents)",
           lambda: service.submit_documents(ref, paths, user_id, on_update=on_update))


def retry_score(ref: str, user: dict) -> None:
    submit(ref, "Risk scorecard (retry)", lambda: service.decide_as(ref, user, "RETRY_SCORE", on_update=on_update))


def decide(ref: str, user: dict, **kw) -> service.View:
    """Synchronous: the underwriter waits for the gate (and the LOS write) to finish."""
    with LOCK:
        return service.decide_as(ref, user, on_update=on_update, **kw)


def retry_write(ref: str, user_id: str) -> service.View:
    with LOCK:
        return service.retry_write(ref, user_id, on_update=on_update)


def bootstrap(wait_s: float = 60) -> int:
    """Create copilot.db, load reference data and register the LOS applications that have a dossier."""
    workbench_sync.init()
    workbench_sync.load_eval_report(config.REPO_ROOT / "eval" / "results" / "report.json")
    deadline = time.monotonic() + wait_s
    while True:
        out = enterprise.los_list_applications()
        if out.ok or time.monotonic() > deadline:
            break
        time.sleep(1)
    if not out.ok:
        log.warning("LOS not reachable at start-up (%s); the queue will be empty until it is", out.message[:80])
        return 0
    n = workbench_sync.sync_applications(out.json, store.application_index())
    # a run that was in progress when the server stopped cannot resume mid-node; show where it is now
    for ref in service.applications():
        v = service.view(ref)
        if not v.exists:
            continue
        workbench_sync.project(ref, v.values, None)
        if v.waiting_for is None and v.next_node:
            workbench_sync.set_run(ref, "needs_human", "The run was interrupted by a restart: start the copilot again")
    return n
