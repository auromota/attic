"""Path helpers shared by the scanner and the hasher."""

from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath

IS_WINDOWS = sys.platform == "win32"


def os_path(path: Path) -> str:
    """Return a string the OS can open even past the 260-character limit on Windows."""
    text = str(path)
    if IS_WINDOWS and not text.startswith("\\\\?\\"):
        if text.startswith("\\\\"):  # UNC share: \\server\share -> \\?\UNC\server\share
            return "\\\\?\\UNC\\" + text[2:]
        return "\\\\?\\" + text
    return text


def to_rel_path(root: Path, path: Path) -> str:
    """Catalog form of a path: relative to the volume root, always '/' separated."""
    return PurePosixPath(*path.relative_to(root).parts).as_posix()


def from_rel_path(root: Path, rel_path: str) -> Path:
    return root.joinpath(*rel_path.split("/"))
