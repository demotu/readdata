"""Shared relative POSIX path validation."""

from __future__ import annotations

from pathlib import PurePosixPath
from urllib.parse import urlsplit


def relative_posix_path(
    path: str | PurePosixPath,
    *,
    label: str = "relative",
) -> PurePosixPath:
    """Validate and return a safe relative POSIX path without parent traversal."""
    text = str(path)
    relative = PurePosixPath(text)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or "\\" in text
        or urlsplit(text).scheme
    ):
        raise ValueError(f"Expected a {label} path such as 'data/file.csv', got {path!r}")
    return relative
