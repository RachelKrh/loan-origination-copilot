"""Mock enterprise services for the SME Loan Origination Copilot.

One FastAPI app exposing the systems the copilot talks to through its adapter layer:
  /los           Loan Origination System
  /bureau        Credit bureau score
  /core-banking  Core banking account lookup
  /scorecard     Existing ML risk scorecard (rules in scorecard_rules.json, stateless)
Plus /admin for reset, fault injection and scorecard reload, and /health. Bank data lives in in-memory SQLite.
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import db, scorecard_engine
from .routers import admin, bureau, core_banking, los, scorecard


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.reset()
    scorecard_engine.load()   # fails fast with a clear message if scorecard_rules.json is invalid
    yield


app = FastAPI(
    title="Northbridge mock enterprise services",
    description="Synthetic LOS, credit bureau, core banking and risk scorecard APIs. Send X-API-Key on every call except /health.",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(los.router)
app.include_router(bureau.router)
app.include_router(core_banking.router)
app.include_router(scorecard.router)
app.include_router(admin.router)


@app.get("/health", tags=["Health"])
def health():
    with db.tx() as c:
        customers = c.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        applications = c.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    return {"status": "ok", "customers": customers, "applications": applications}
