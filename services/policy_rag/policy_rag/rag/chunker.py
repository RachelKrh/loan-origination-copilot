from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


HEADING = re.compile(
    r"^(?:Chapter\s+\d+\.|Annexure\s+[A-Z]\.|Appendix\s+[A-Z]\.|"
    r"\d+(?:\.\d+){0,3}\s+[A-Z][^\n]{0,150})",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Chunk:
    text: str
    chapter: str
    section_or_clause: str
    page_start: int
    page_end: int
    chunk_index: int


def _split_words(text: str, chunk_words: int, overlap_words: int) -> Iterable[str]:
    words = text.split()
    if not words:
        return
    start = 0
    while start < len(words):
        end = min(start + chunk_words, len(words))
        yield " ".join(words[start:end])
        if end == len(words):
            break
        start = end - overlap_words


def chunk_pages(
    pages: list[tuple[int, str]], chunk_words: int = 550, overlap_words: int = 80
) -> list[Chunk]:
    if chunk_words <= 0 or overlap_words < 0 or overlap_words >= chunk_words:
        raise ValueError("Require chunk_words > overlap_words >= 0.")
    result: list[Chunk] = []
    current_heading = "Unsectioned"
    current_section = "Unsectioned"
    index = 0
    for page_number, text in pages:
        group: list[str] = []

        def flush() -> None:
            nonlocal index
            body = "\n".join(group).strip()
            group.clear()
            if not body:
                return
            for part in _split_words(body, chunk_words, overlap_words):
                content = f"{current_heading}\n{current_section}\n{part}".strip()
                result.append(
                    Chunk(
                        text=content,
                        chapter=current_heading,
                        section_or_clause=current_section,
                        page_start=page_number,
                        page_end=page_number,
                        chunk_index=index,
                    )
                )
                index += 1

        for line in text.splitlines():
            cleaned = line.strip()
            if not cleaned:
                flush()
                continue
            if HEADING.match(cleaned):
                flush()
                if cleaned.lower().startswith(("chapter ", "annexure ", "appendix ")):
                    current_heading = cleaned
                    current_section = cleaned
                else:
                    current_section = cleaned
            group.append(cleaned)
        flush()
    return result
