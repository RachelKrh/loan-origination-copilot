"""Backend for the underwriter workbench (combined build).

Hosts the agent workflow in-process (app/engine.py -> src/loan_agents) and serves the React screens.
The screens read copilot.db, which the workflow's projector keeps current after every node. Bank systems
(LOS, bureau, core banking, scorecard) are services/mock_services; policy retrieval is services/policy_rag.
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from loan_agents.logs import setup_logging

from . import config, engine
from .routers import actions, alerts, applications, quality

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()  # JSON lines to stdout and var/app.log, so alerts and bank calls reach Loki
    n = engine.bootstrap()
    logging.getLogger("workbench").info("copilot.db at %s; %d new application(s) registered", config.DB_PATH, n)
    engine.ensure_worker()
    yield


app = FastAPI(title="Northbridge underwriter workbench API", version="1.0.0", lifespan=lifespan)
app.include_router(applications.router)
app.include_router(quality.router)
app.include_router(actions.router)
app.include_router(alerts.router)

if config.FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=config.FRONTEND_DIST, html=True), name="ui")
