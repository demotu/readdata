"""Figshare v2 public article file lookup."""

from __future__ import annotations

import json
from dataclasses import dataclass

FIGSHARE_ARTICLE = "https://api.figshare.com/v2/articles/{article}"
FIGSHARE_ARTICLE_VERSION = "https://api.figshare.com/v2/articles/{article}/versions/{version}"


@dataclass(frozen=True)
class FigshareFile:
    """Metadata for a single file in a public Figshare article."""

    id: int
    name: str
    download_url: str
    size: int | None = None
    md5: str | None = None


def validate_article(article: int | str, version: int | str | None = None) -> tuple[str, str | None]:
    """Validate numeric Figshare article and optional version identifiers."""
    article_str = str(article).strip()
    if not article_str or not article_str.isascii() or not article_str.isdecimal() or int(article_str) < 1:
        raise ValueError(f"Expected a positive numeric Figshare article ID, got {article!r}")
    version_str: str | None = None
    if version is not None:
        version_str = str(version).strip()
        if (
            not version_str
            or not version_str.isascii()
            or not version_str.isdecimal()
            or int(version_str) < 1
        ):
            raise ValueError(f"Expected a positive numeric Figshare version, got {version!r}")
    return article_str, version_str


def article_url(article: str, version: str | None = None) -> str:
    """Return the Figshare v2 API endpoint URL for an article (optionally pinned to a version)."""
    if version is not None:
        return FIGSHARE_ARTICLE_VERSION.format(article=article, version=version)
    return FIGSHARE_ARTICLE.format(article=article)


def fetch_files(
    article: str,
    version: str | None = None,
    *,
    timeout: float = 30.0,
    retries: int = 2,
) -> dict[str, FigshareFile]:
    """Fetch the filename -> FigshareFile index for a public Figshare article."""
    import urllib3

    url = article_url(article, version)
    response = urllib3.request("GET", url, timeout=timeout, retries=retries)
    if response.status != 200:
        raise OSError(f"Cannot load Figshare article {article}: HTTP {response.status} from {url}")
    payload = json.loads(response.data.decode("utf-8"))
    files: dict[str, FigshareFile] = {}
    for item in payload.get("files", []):
        name = item.get("name")
        download_url = item.get("download_url")
        if not name or not download_url:
            continue
        files[name] = FigshareFile(
            id=int(item["id"]),
            name=str(name),
            download_url=str(download_url),
            size=int(item["size"]) if item.get("size") is not None else None,
            md5=item.get("computed_md5") or item.get("supplied_md5"),
        )
    return files
