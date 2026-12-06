"""Shared SHA-256 normalization and streaming file hashing (Python >=3.10)."""

from __future__ import annotations

import hashlib
from pathlib import Path


def normalize_sha256(digest: str) -> str:
    """Validate and normalize a 64-char hex SHA-256 digest (optional ``sha256:`` prefix)."""
    if not isinstance(digest, str):
        raise ValueError(f"Expected a 64-character hexadecimal SHA-256 digest, got {digest!r}")
    normalized = digest.strip().lower().removeprefix("sha256:")
    if len(normalized) != 64 or any(c not in "0123456789abcdef" for c in normalized):
        raise ValueError(f"Expected a 64-character hexadecimal SHA-256 digest, got {digest!r}")
    return normalized


def file_sha256(path: Path) -> str:
    """Compute the hexadecimal SHA-256 digest of a local file in 1 MiB chunks."""
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()
