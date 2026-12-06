"""Figshare v2 public article file lookup."""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import urlsplit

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
) -> dict[str, tuple[FigshareFile, ...]]:
    """Fetch the filename -> files index for a public Figshare article.

    Figshare allows several files with the same name in one article, so each name maps to
    every file that carries it, in API order. Use :func:`find_file` to resolve a single file.
    """
    import urllib3

    url = article_url(article, version)
    retry = urllib3.Retry(
        total=None,
        connect=retries,
        read=retries,
        status=retries,
        other=retries,
        redirect=10,
    )
    response = urllib3.request("GET", url, timeout=timeout, retries=retry)
    if response.status != 200:
        raise OSError(f"Cannot load Figshare article {article}: HTTP {response.status} from {url}")
    payload = json.loads(response.data.decode("utf-8"))
    files: dict[str, list[FigshareFile]] = {}
    for item in payload.get("files", []):
        name = item.get("name")
        download_url = item.get("download_url")
        file_id = item.get("id")
        if not name or not download_url or file_id is None:
            continue
        url_str = str(download_url)
        if urlsplit(url_str).scheme not in ("http", "https"):
            raise ValueError(f"Unsupported Figshare download URL for {name!r}: {download_url!r}")
        files.setdefault(str(name), []).append(
            FigshareFile(
                id=int(file_id),
                name=str(name),
                download_url=url_str,
                size=int(item["size"]) if item.get("size") is not None else None,
                md5=item.get("computed_md5") or item.get("supplied_md5"),
            )
        )
    return {name: tuple(entries) for name, entries in files.items()}


def find_file(
    files: dict[str, tuple[FigshareFile, ...]],
    name: str,
    *,
    article: str,
    version: str | None,
) -> FigshareFile:
    """Return the one file called ``name`` (or its flat ``dir_file`` spelling) in an article.

    Raises ``FileNotFoundError`` when no file has the name and ``LookupError`` when several
    files share it, rather than silently picking one of them.
    """
    requested = name
    matches = files.get(name)
    if matches is None and "/" in name:
        name = name.replace("/", "_")
        matches = files.get(name)
    label = f"Figshare article {article}" + (f" v{version}" if version is not None else "")
    if not matches:
        raise FileNotFoundError(f"File {requested!r} not found in {label}")
    if len(matches) > 1:
        described = ", ".join(
            f"{entry.id} ({f'{entry.size} bytes' if entry.size is not None else 'unknown size'})"
            for entry in matches
        )
        hint = (
            "pin version= to a version of the article in which the name is unique"
            if version is None
            else "download the file you need by its ID instead"
        )
        raise LookupError(
            f"{label} has {len(matches)} different files named {name!r} (file IDs {described}), "
            f"so readdata cannot tell which one you mean; {hint}"
        )
    return matches[0]
