"""HTTP API over the real (synthetic) policy manual, lexical backend."""
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from policy_rag import api, sections

REPO = Path(__file__).resolve().parents[3]
EVAL = REPO / "eval" / "policy_retrieval_20.yaml"


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


@pytest.fixture(scope="session")
def cache(tmp_path_factory):
    p = tmp_path_factory.mktemp("rag") / "policy_sections.json"
    sections.load_or_build(cache=p)
    return p


@pytest.fixture()
def client(cache, monkeypatch):
    monkeypatch.setenv("POLICY_SECTIONS_PATH", str(cache))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("RAG_API_KEY", raising=False)
    api.reset_index()
    with TestClient(api.app) as c:
        yield c
    api.reset_index()


def test_health_reports_all_sections(client):
    h = client.get("/health").json()
    assert h["sections"] == 147 and h["backend"] == "lexical" and h["version"] == "CPM-2026"


def test_search_returns_clause_ids(client):
    r = client.post("/search", json={"query": "minimum business vintage eligibility criteria", "top_k": 4}).json()
    assert r["backend"] == "lexical" and len(r["chunks"]) == 4
    for c in r["chunks"]:
        assert c["clause_id"] and c["page"] and c["source_doc"].endswith(".pdf") and 0 <= c["score"] <= 1


def test_filter_and_citation_verifiable(client):
    hits = client.post("/search", json={"query": "assessment methods working capital", "filters": {"clause_id": "6.1"}}).json()["chunks"]
    assert hits and {c["clause_id"] for c in hits} == {"6.1"}
    full = client.get("/clauses/6.1").json()
    assert full["section_title"] == "6.1 Assessment methods" and full["page"] == 130
    sentence = re.split(r"(?<=\.)\s+", hits[0]["text"])[1]
    assert norm(sentence) in norm(full["text"])


def test_filter_without_match_is_empty(client):
    assert client.post("/search", json={"query": "x", "filters": {"clause_id": "99.9"}}).json()["chunks"] == []


def test_unknown_clause_404(client):
    assert client.get("/clauses/99.9").status_code == 404


def test_clause_list_and_annexures(client):
    ids = {c["clause_id"] for c in client.get("/clauses").json()}
    assert {"1.1", "16.9", "AnnexA", "AnnexB", "AnnexC"} <= ids


def test_api_key_enforced(client, monkeypatch):
    monkeypatch.setenv("RAG_API_KEY", "secret")
    assert client.get("/clauses/6.1").status_code == 401
    assert client.get("/clauses/6.1", headers={"x-api-key": "secret"}).status_code == 200
    assert client.get("/health").status_code == 200


def test_embeddings_failure_falls_back_to_lexical(client, monkeypatch):
    monkeypatch.setattr(api, "_embeddings_available", lambda: True)
    def boom(*a, **k):
        raise ConnectionError("no network")
    monkeypatch.setattr(api, "_embedding_search", boom)
    r = client.post("/search", json={"query": "drawing power"}).json()
    assert r["backend"] == "lexical (fallback: ConnectionError)" and r["chunks"]


def test_retrieval_eval_top3(client):
    qs = yaml.safe_load(EVAL.read_text())["questions"]
    assert len(qs) == 20
    hit = 0
    for q in qs:
        chunks = client.post("/search", json={"query": q["question"], "top_k": 10}).json()["chunks"]
        ranked = list(dict.fromkeys(c["clause_id"] for c in chunks))
        hit += any(c in q["expected_clause_ids"] for c in ranked[:3])
    assert hit / len(qs) >= 0.85
