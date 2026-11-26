from __future__ import annotations

from pathlib import Path


SUPPORTED_SUFFIXES = {".pdf"}


def discover_application_folders(root: Path) -> list[Path]:
    if not root.is_dir():
        raise FileNotFoundError(f"Applications root does not exist: {root}")
    return sorted(path for path in root.iterdir() if path.is_dir())


def discover_documents(folder: Path) -> list[Path]:
    return sorted(
        path
        for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )
