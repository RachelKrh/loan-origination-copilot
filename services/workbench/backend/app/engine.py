"""Bridge between the workbench and the agent workflow (src/loan_agents).

Workflow runs go through a pool of worker threads (COPILOT_WORKERS, default 5), so several applications
are processed in parallel. Each application has its own lock: one application never runs two jobs at once,
and the underwriter's decision waits only for that application's run. Shared state is safe for concurrent
use: LangGraph's SqliteSaver has its own lock, and copilot.db is written under the projection's write lock
(loan_agents.workbench_sync). After every node the state is projected into copilot.db, which is what the
screens read while the agents are still running.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time

from loan_agents import service, workbench_sync
from loan_agents.documents import store
from loan_agents.tools import enterprise

from . import config

log = logging.getLogger("workbench.engine")
WORKERS = max(1, int(os.environ.get("COPILOT_WORKERS", "5")))
_jobs: queue.Queue = queue.Queue()
_workers: list[threading.Thread] = []
_workers_guard = threading.Lock()
_app_locks: dict[str, threading.RLock] = {}
_app_locks_guard = threading.Lock()


def app_lock(ref: str) -> threading.RLock:
    with _app_locks_guard:
        return _app_locks.setdefault(ref, threading.RLock())


def on_update(ref: str, state: dict, next_node: str | None) -> None:
    workbench_sync.project(ref, state, next_node)


def _loop() -> None:
    while True:
        ref, label, fn = _jobs.get()
        try:
            with app_lock(ref):
                workbench_sync.set_run(ref, "running", f"Running: {label}")
                fn()
        except Exception as e:  # noqa: BLE001 - never kill a worker; show it on the case
            log.exception("job failed for %s", ref)
            workbench_sync.set_run(ref, "needs_human", f"Needs a person: {type(e).__name__}: {str(e)[:200]}")
        finally:
            _jobs.task_done()


def ensure_worker() -> None:
    with _workers_guard:
        _workers[:] = [w for w in _workers if w.is_alive()]
        while len(_workers) < WORKERS:
            w = threading.Thread(target=_loop, name=f"copilot-worker-{len(_workers) + 1}", daemon=True)
            w.start()
            _workers.append(w)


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
    with app_lock(ref):
        return service.decide_as(ref, user, on_update=on_update, **kw)


def retry_write(ref: str, user_id: str) -> service.View:
    with app_lock(ref):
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
