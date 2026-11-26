from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PageText:
    page_number: int
    text: str


@dataclass(frozen=True)
class ExtractedDocument:
    source_path: str
    sha256: str
    document_type: str
    pages: list[PageText]
    fields: dict[str, dict[str, Any]]
    warnings: list[str]


def serializable_document(document: ExtractedDocument) -> dict[str, Any]:
    result = asdict(document)
    result["source_path"] = str(Path(document.source_path))
    return result
