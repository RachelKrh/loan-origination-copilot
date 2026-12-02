"""Workflow engine: several applications run in parallel, one application never runs two jobs at once."""
import threading
import time

import pytest

from conftest import ROOT, _import_isolated


@pytest.fixture
def engine(workspace, monkeypatch):
    _import_isolated(ROOT / "services" / "workbench" / "backend", "app.engine", "WORKERS")
    import sys
    eng = sys.modules["app.engine"]
    monkeypatch.setattr(eng.workbench_sync, "set_run", lambda *a, **k: None)   # no database needed here
    return eng


def _tracker():
    lock = threading.Lock()
    state = {"now": 0, "peak": 0, "per_app_now": {}, "per_app_peak": {}}

    def job(ref, hold_s):
        def run():
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
                n = state["per_app_now"].get(ref, 0) + 1
                state["per_app_now"][ref] = n
                state["per_app_peak"][ref] = max(state["per_app_peak"].get(ref, 0), n)
            time.sleep(hold_s)
            with lock:
                state["now"] -= 1
                state["per_app_now"][ref] -= 1
        return run
    return state, job


def test_five_applications_run_in_parallel(engine):
    state, job = _tracker()
    start = time.monotonic()
    for i in range(5):
        ref = f"LN-TEST-{i}"
        engine.submit(ref, "test job", job(ref, 0.5))
    engine._jobs.join()
    elapsed = time.monotonic() - start
    assert state["peak"] == 5, f"expected 5 jobs at once, saw {state['peak']}"
    assert elapsed < 1.5, f"five 0.5 s jobs took {elapsed:.2f}s: they did not overlap"


def test_one_application_never_runs_two_jobs_at_once(engine):
    state, job = _tracker()
    for _ in range(3):
        engine.submit("LN-TEST-SAME", "test job", job("LN-TEST-SAME", 0.2))
    engine._jobs.join()
    assert state["per_app_peak"]["LN-TEST-SAME"] == 1
