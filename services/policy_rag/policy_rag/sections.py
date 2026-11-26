"""Section-level parsing of the credit policy manual for clause citations.

Each numbered section (e.g. "6.1 Assessment methods") and each annexure becomes one clause with
its full text and page range. Sections are also split into overlapping chunks for retrieval.
The result is cached as JSON keyed by the PDF's sha256.

    python -m policy_rag.sections            # build (or reuse) the cache and print counts
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from policy_rag.ingestion.pdf_extract import extract_pdf_pages
from policy_rag.rag.chunker import _split_words

SERVICE_ROOT = Path(__file__).resolve().parents[1]          # services/policy_rag
REPO_ROOT = SERVICE_ROOT.parents[1]                          # repo root
DEFAULT_PDF = REPO_ROOT / "data" / "policy" / "RBI_Credit_Policy_Manual_SME_Synthetic.pdf"
DEFAULT_CACHE = REPO_ROOT / "var" / "policy_sections.json"
CHUNK_WORDS, CHUNK_OVERLAP = 180, 40
PARSER_VERSION = "sections-v1"

FOOTER = re.compile(r"^SYNTHETIC TRAINING MANUAL - NOT AN OFFICIAL PUBLICATION.*$", re.IGNORECASE)
SECTION = re.compile(r"^(\d+\.\d+)\s+([A-Z].*)$")
ANNEX = re.compile(r"^Annexure ([A-C])\.\s*(.*)$")
CHAPTER = re.compile(r"^Chapter (\d+)\.\s*(.*)$")


def pdf_path() -> Path:
    return Path(os.getenv("POLICY_PDF") or DEFAULT_PDF)


def cache_path() -> Path:
    p = Path(os.getenv("POLICY_SECTIONS_PATH") or DEFAULT_CACHE)
    return p if p.is_absolute() else REPO_ROOT / p


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _toc(lines: list[str]) -> dict[str, str]:
    """Chapter number -> full chapter title from the contents page."""
    out = {}
    for line in lines:
        m = CHAPTER.match(line.strip())
        if m:
            out[m.group(1)] = f"Chapter {m.group(1)}. {m.group(2).strip()}"
    return out


def parse(pdf: Path) -> list[dict[str, Any]]:
    pages, _ = extract_pdf_pages(pdf)
    toc: dict[str, str] = {}
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    chapter = ""
    pending_intro: list[tuple[int, str]] = []   # chapter intro lines before the first section

    def start(clause_id: str, title: str, page: int) -> None:
        nonlocal current, pending_intro
        current = {"clause_id": clause_id, "title": title.strip(), "chapter": chapter,
                   "page_start": page, "page_end": page, "_lines": [t for _, t in pending_intro]}
        if pending_intro:
            current["page_start"] = pending_intro[0][0]
        pending_intro = []
        sections.append(current)

    for page in pages:
        lines = [l.strip() for l in page.text.splitlines()]
        lines = [l for l in lines if l and not FOOTER.match(l)]
        if page.page_number <= 2:          # title page and table of contents
            toc.update(_toc(lines))
            continue
        i = 0
        while i < len(lines):
            line = lines[i]
            if m := CHAPTER.match(line):
                full = toc.get(m.group(1), line)
                chapter = full
                # chapter titles can wrap onto the next line; skip the continuation
                joined = _norm(line)
                while i + 1 < len(lines) and len(joined) < len(full) \
                        and full.startswith(_norm(joined + " " + lines[i + 1])):
                    joined = _norm(joined + " " + lines[i + 1])
                    i += 1
                current = None
                i += 1
                continue
            if (m := SECTION.match(line)) and not line.endswith("."):
                start(m.group(1), m.group(2), page.page_number)
            elif m := ANNEX.match(line):
                chapter = line
                start(f"Annex{m.group(1)}", m.group(2), page.page_number)
            elif current is None:
                pending_intro.append((page.page_number, line))
            else:
                current["_lines"].append(line)
                current["page_end"] = page.page_number
            i += 1
    for s in sections:
        s["text"] = _norm(" ".join(s.pop("_lines")))
    return sections


def chunk(sections: list[dict[str, Any]], version: str) -> list[dict[str, Any]]:
    out = []
    for s in sections:
        for n, part in enumerate(_split_words(s["text"], CHUNK_WORDS, CHUNK_OVERLAP)):
            out.append({"chunk_id": f"{version}:{s['clause_id']}:{n}", "clause_id": s["clause_id"],
                        "title": s["title"], "chapter": s["chapter"], "page_start": s["page_start"],
                        "page_end": s["page_end"], "text": part})
    return out


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_or_build(pdf: Path | None = None, cache: Path | None = None, version: str = "CPM-2026") -> dict[str, Any]:
    pdf = pdf or pdf_path()
    cache = cache or cache_path()
    digest = _sha256(pdf)
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if (data.get("pdf_sha256") == digest and data.get("parser_version") == PARSER_VERSION
                    and data.get("version") == version):
                return data
        except (ValueError, OSError):
            pass
    t0 = time.monotonic()
    sections = parse(pdf)
    data = {"pdf_sha256": digest, "parser_version": PARSER_VERSION, "version": version,
            "manual": pdf.name, "sections": sections, "chunks": chunk(sections, version),
            "build_seconds": round(time.monotonic() - t0, 2)}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


def main() -> int:
    t0 = time.monotonic()
    data = load_or_build(version=os.getenv("POLICY_VERSION", "CPM-2026"))
    print(json.dumps({"manual": data["manual"], "sections": len(data["sections"]), "chunks": len(data["chunks"]),
                      "cache": str(cache_path()), "seconds": round(time.monotonic() - t0, 2)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
