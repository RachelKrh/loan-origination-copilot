from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from policy_rag.config import Settings
from policy_rag.rag.retrieve import retrieve_policy


def evaluate(
    settings: Settings, dataset_path: Path, top_k: int = 5
) -> dict[str, Any]:
    if not dataset_path.is_file():
        raise FileNotFoundError(f"Evaluation dataset not found: {dataset_path}")
    cases = []
    with dataset_path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at {dataset_path}:{line_number}: {exc}") from exc
            if "question" not in case:
                raise ValueError(f"Missing question at {dataset_path}:{line_number}")
            cases.append(case)
    if not cases:
        raise ValueError("Evaluation dataset contains no questions.")

    results = []
    retrieval_hits = 0
    citation_hits = 0
    expected_answerable = 0
    abstain_correct = 0
    for case in cases:
        hits = retrieve_policy(settings, case["question"], top_k=top_k)
        expected = case.get("expected_source_path")
        hit = bool(
            expected
            and any(
                item["citation"].get("source_path") == expected
                and (
                    not case.get("expected_chapter")
                    or case["expected_chapter"].lower()
                    in str(item["citation"].get("chapter", "")).lower()
                )
                for item in hits
            )
        )
        expected_answerable = expected is not None
        retrieval_hits += int(hit)
        citation_hits += int(
            expected_answerable
            and any(item["citation"].get("page_start") for item in hits)
        )
        abstain_correct += int(not expected_answerable and not hits)
        results.append(
            {
                "id": case.get("id"),
                "question": case["question"],
                "retrieved_count": len(hits),
                "expected_evidence_retrieved": hit if expected_answerable else None,
                "abstained": not hits,
                "citations": [item["citation"] for item in hits],
            }
        )
    answerable_count = sum(
        1 for case in cases if case.get("expected_source_path") is not None
    )
    unanswerable_count = len(cases) - answerable_count
    return {
        "dataset": str(dataset_path),
        "questions": len(cases),
        f"source_recall_at_{top_k}": (
            retrieval_hits / answerable_count if answerable_count else None
        ),
        "citation_page_coverage": (
            citation_hits / answerable_count if answerable_count else None
        ),
        "unanswerable_abstention_rate": (
            abstain_correct / unanswerable_count if unanswerable_count else None
        ),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate policy retrieval against JSONL cases.")
    parser.add_argument("--dataset", type=Path, default=Path("tests/fixtures/rag_questions.jsonl"))
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        result = evaluate(Settings.from_env(), args.dataset, args.top_k)
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        print(f"Evaluation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
