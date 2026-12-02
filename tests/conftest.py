"""Shared fixtures. Integration tests run the REAL services in-process on free ports:
services/mock_services (LOS, bureau, core banking, scorecard, with the 50-application seed) and
services/policy_rag (the 412-page manual, lexical backend). The LLM runs in offline mode."""
import os
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]

# Tests never call a live model, even when OPENAI_API_KEY is set in .env. Set before any settings load.
os.environ.setdefault("LLM_OFFLINE", "true")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Server(uvicorn.Server):
    def install_signal_handlers(self):  # running in a thread
        pass


def _serve(app, health: str) -> str:
    port = _free_port()
    server = _Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(400):
        try:
            if httpx.get(f"{url}{health}", timeout=0.5).status_code == 200:
                return url
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"server for {health} failed to start")


def _import_isolated(app_dir: Path, module: str, attr: str = "app"):
    """Both mock_services and the workbench backend use the top-level package name `app`."""
    for k in [k for k in sys.modules if k == "app" or k.startswith("app.")]:
        del sys.modules[k]
    sys.path.insert(0, str(app_dir))
    try:
        mod = __import__(module, fromlist=[attr])
        return getattr(mod, attr)
    finally:
        sys.path.remove(str(app_dir))


@pytest.fixture(scope="session")
def services(tmp_path_factory):
    """Start mock_services + policy_rag once per test session."""
    os.environ.pop("MOCK_SEED_PATH", None)  # the 50-application demo seed
    os.environ["MOCK_API_KEY"] = "dev-key"
    os.environ["POLICY_SECTIONS_PATH"] = str(tmp_path_factory.mktemp("rag") / "policy_sections.json")
    os.environ.pop("OPENAI_API_KEY", None)
    mock_app = _import_isolated(ROOT / "services" / "mock_services", "app.main")
    for k in [k for k in sys.modules if k == "app" or k.startswith("app.")]:
        del sys.modules[k]  # free the name for the workbench backend
    sys.path.insert(0, str(ROOT / "services" / "policy_rag"))
    from policy_rag.api import app as rag_app
    return {"mocks": _serve(mock_app, "/health"), "rag": _serve(rag_app, "/health")}


@pytest.fixture
def workspace(tmp_path, monkeypatch, services):
    """Fresh engine state (data dir, checkpoints, copilot.db) pointed at the session services."""
    from loan_agents import graph
    from loan_agents.common import settings
    from loan_agents.rag import retrieve
    from loan_agents.scorecard import client
    from loan_agents.tools import enterprise
    env = {"LLM_OFFLINE": "true", "DATA_DIR": str(tmp_path / "var"),
           "CHECKPOINT_DB": str(tmp_path / "var" / "checkpoints.sqlite"),
           "WORKBENCH_DB": str(tmp_path / "var" / "copilot.db"), "RAG_BASE_URL": services["rag"],
           "MOCK_API_KEY": "dev-key", "SCORECARD_DEADLINE_S": "10"}
    for k in ("LOS", "BUREAU", "CORE_BANKING", "SCORECARD"):
        env[f"{k}_BASE_URL"] = services["mocks"]
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    settings.get_settings.cache_clear()
    graph.reset_singletons()
    retrieve.reset_retriever()
    for b in list(enterprise.BREAKERS.values()) + [client.SCORECARD_BREAKER, retrieve.RemoteRagRetriever._breaker]:
        b.record_success()
    httpx.post(f"{services['mocks']}/admin/reset", headers={"X-API-Key": "dev-key"})
    yield tmp_path
    httpx.post(f"{services['mocks']}/admin/reset", headers={"X-API-Key": "dev-key"})
    settings.get_settings.cache_clear()
    graph.reset_singletons()
    retrieve.reset_retriever()


def fault(services, service: str, spec: dict | None):
    h = {"X-API-Key": "dev-key"}
    if spec is None:
        httpx.delete(f"{services['mocks']}/admin/faults", headers=h)
    else:
        httpx.put(f"{services['mocks']}/admin/faults/{service}", json=spec, headers=h)


@pytest.fixture
def uw():
    from loan_agents.auth import get_user
    return get_user("uw-01")
