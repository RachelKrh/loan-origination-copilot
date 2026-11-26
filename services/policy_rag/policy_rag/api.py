"""HTTP API over the credit policy manual (R3's policy RAG), used by the copilot via RAG_BASE_URL.

    uvicorn policy_rag.api:app --app-dir services/policy_rag --port 8200

Backends:
  * "openai-embeddings": R3's Chroma index (text-embedding-3-small), when OPENAI_API_KEY is set and
    the index exists at CHROMA_PERSIST_DIRECTORY. Any error falls back to lexical for that request.
  * "lexical": BM25 over section chunks of the manual. No external calls; always available.

Clause IDs are section numbers ("6.1") or annexures ("AnnexC"). GET /clauses/{id} returns the whole
section so a quoted sentence can be verified by substring match.
"""
from __future__ import annotations

import math
import os
import re
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from policy_rag import sections as sec

STOP = set("""a an and are as at be by for from has have how in into is it its of on or should that the their this
to under was were what when where which who will with does do can must any all our we i if""".split())
TOKEN = re.compile(r"[a-z0-9]+")
K1, B = 1.5, 0.75


def _tokens(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in STOP]


class Index:
    def __init__(self, data: dict[str, Any]) -> None:
        self.manual = data["manual"]
        self.version = data["version"]
        self.sections = {s["clause_id"]: s for s in data["sections"]}
        self.chunks = data["chunks"]
        self.docs = [_tokens(c["title"]) * 2 + _tokens(c["text"]) for c in self.chunks]
        self.lens = [len(d) for d in self.docs]
        self.avg = sum(self.lens) / max(1, len(self.lens))
        self.tf = [Counter(d) for d in self.docs]
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def bm25(self, query: str, top_k: int, clause_id: str | None) -> list[tuple[float, dict]]:
        q = _tokens(query)
        scored = []
        for i, c in enumerate(self.chunks):
            if clause_id and c["clause_id"] != clause_id:
                continue
            tf, dl = self.tf[i], self.lens[i]
            s = sum(self.idf.get(t, 0) * tf[t] * (K1 + 1) / (tf[t] + K1 * (1 - B + B * dl / self.avg))
                    for t in q if t in tf)
            scored.append((s, c))
        scored.sort(key=lambda p: -p[0])
        top = scored[:top_k]
        mx = top[0][0] if top and top[0][0] > 0 else 1.0
        return [(round(s / mx, 4), c) for s, c in top]

    def chunk_json(self, c: dict, score: float, text: str | None = None) -> dict[str, Any]:
        s = self.sections.get(c["clause_id"], c)
        return {"text": text if text is not None else c["text"], "source_doc": self.manual,
                "clause_id": c["clause_id"], "section_title": f"{c['clause_id']} {s['title']}",
                "version": self.version, "effective_date": None, "page": s["page_start"],
                "page_end": s["page_end"], "chapter": s["chapter"],
                "chunk_id": c.get("chunk_id", f"{self.version}:{c['clause_id']}"), "score": score,
                "source_status": "synthetic_training_only"}

    def section_json(self, clause_id: str) -> dict[str, Any] | None:
        s = self.sections.get(clause_id)
        if not s:
            return None
        return self.chunk_json({**s, "chunk_id": f"{self.version}:{clause_id}"}, 1.0, s["text"])


_index: Index | None = None


def index() -> Index:
    global _index
    if _index is None:
        _index = Index(sec.load_or_build(version=os.getenv("POLICY_VERSION", "CPM-2026")))
    return _index


def reset_index() -> None:
    global _index
    _index = None


def _embeddings_available() -> bool:
    from policy_rag.rag.embeddings import azure_configured
    if not (os.getenv("OPENAI_API_KEY") or azure_configured()):
        return False
    d = Path(os.getenv("CHROMA_PERSIST_DIRECTORY", sec.SERVICE_ROOT / "runtime" / "chroma"))
    return (d / "chroma.sqlite3").exists()


def backend_name() -> str:
    return "openai-embeddings" if _embeddings_available() else "lexical"


def _embedding_search(query: str, top_k: int, clause_id: str | None) -> list[dict[str, Any]]:
    from policy_rag.config import Settings
    from policy_rag.rag.retrieve import retrieve_policy
    ix = index()
    hits = retrieve_policy(Settings.from_env(), query, top_k=top_k * 3 if clause_id else top_k)
    out = []
    for h in hits:
        heading = str(h["citation"].get("section_or_clause") or "")
        m = re.match(r"^(\d+\.\d+)\b", heading) or re.match(r"^Annexure ([A-C])\.", heading)
        if not m:
            continue
        cid = m.group(1) if "." in m.group(1) else f"Annex{m.group(1)}"
        if cid not in ix.sections or (clause_id and cid != clause_id):
            continue
        out.append(ix.chunk_json({"clause_id": cid, "chunk_id": h["citation"].get("chunk_id")},
                                 round(1 - float(h["distance"]), 4), h["text"]))
    return out[:top_k]


def require_key(x_api_key: str | None = Header(default=None, alias="x-api-key")) -> None:
    expected = os.getenv("RAG_API_KEY")
    if expected and not (x_api_key and secrets.compare_digest(x_api_key, expected)):
        raise HTTPException(401, "Missing or invalid x-api-key")


@asynccontextmanager
async def lifespan(app: FastAPI):
    index()
    yield


app = FastAPI(title="Northbridge policy RAG", version="1.0.0", lifespan=lifespan)


class Filters(BaseModel):
    clause_id: str | None = None


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(4, ge=1, le=20)
    filters: Filters = Field(default_factory=Filters)


@app.get("/health")
def health():
    ix = index()
    return {"status": "ok", "backend": backend_name(), "sections": len(ix.sections), "chunks": len(ix.chunks),
            "manual": ix.manual, "version": ix.version, "source_status": "synthetic_training_only"}


@app.post("/search", dependencies=[Depends(require_key)])
def search(body: SearchIn):
    ix = index()
    cid = body.filters.clause_id
    backend = backend_name()
    if backend == "openai-embeddings":
        try:
            return {"backend": backend, "chunks": _embedding_search(body.query, body.top_k, cid)}
        except Exception as e:  # noqa: BLE001 - degrade to lexical, report it
            backend = f"lexical (fallback: {type(e).__name__})"
    hits = ix.bm25(body.query, body.top_k, cid)
    return {"backend": backend, "chunks": [ix.chunk_json(c, s) for s, c in hits]}


@app.get("/clauses", dependencies=[Depends(require_key)])
def clauses():
    return [{k: s[k] for k in ("clause_id", "title", "chapter", "page_start", "page_end")}
            for s in index().sections.values()]


@app.get("/clauses/{clause_id}", dependencies=[Depends(require_key)])
def clause(clause_id: str):
    out = index().section_json(clause_id)
    if out is None:
        raise HTTPException(404, f"Clause {clause_id} not found in the policy index")
    return out
