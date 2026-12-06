"""Local-first repository, GitHub, Figshare, and HTTP file resolution with atomic temp caching."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import tempfile
import threading
import warnings
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from . import _figshare
from ._hash import file_sha256 as _file_sha256
from ._hash import normalize_sha256 as _normalize_sha256
from ._paths import relative_posix_path

DEFAULT_CACHE_DIR_NAME = "readdata-cache"
# Used for the rest of the process when the per-user cache directory is not private.
_fallback_cache_root: Path | None = None
_fallback_cache_lock = threading.Lock()


def _default_cache_root() -> Path:
    """Return a cache directory under the system temp directory that only this user can write.

    On POSIX systems ``/tmp`` is shared by all users, so the directory name includes the user ID
    and is used only if it is a real directory owned by this user with no group or other
    permissions. Otherwise downloads go to a fresh private directory for the rest of the process.
    """
    base = Path(tempfile.gettempdir())
    getuid = getattr(os, "getuid", None)
    if getuid is None or sys.platform == "emscripten":
        # Windows temp directories are per-user, and the browser file system is private to the page.
        return base / DEFAULT_CACHE_DIR_NAME
    uid = getuid()
    root = base / f"{DEFAULT_CACHE_DIR_NAME}-{uid}"
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
    except OSError:
        info = None
    if info is not None and stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077:
        return root

    global _fallback_cache_root
    with _fallback_cache_lock:
        if _fallback_cache_root is None:
            _fallback_cache_root = Path(tempfile.mkdtemp(prefix=f"{DEFAULT_CACHE_DIR_NAME}-"))
            warnings.warn(
                f"Not using cache directory {root}: it is not a private directory owned by the current "
                f"user. Caching downloads in {_fallback_cache_root} for this session instead; pass "
                "cache_dir= to choose a permanent location.",
                RuntimeWarning,
                stacklevel=4,
            )
        return _fallback_cache_root


def _normalize_base_url(base_url: str) -> str:
    url = urlsplit(base_url)
    if url.scheme not in ("http", "https") or not url.netloc or url.query or url.fragment:
        raise ValueError(f"Expected an HTTP(S) base directory URL, got {base_url!r}")
    return base_url.rstrip("/") + "/"


def _default_start_dir() -> Path | None:
    mo = sys.modules.get("marimo")
    if mo is not None:
        notebook_dir = getattr(mo, "notebook_dir", None)
        if callable(notebook_dir):
            location = notebook_dir()
            if location is not None:
                return Path(location).resolve()
    try:
        return Path.cwd().resolve()
    except OSError:
        return None


def _search_dirs(directory: Path) -> list[Path]:
    """Return ``directory`` and, inside a git checkout, its parents up to the checkout root.

    Outside a checkout only ``directory`` itself is searched, so an unrelated file with the same
    name in a parent folder is never used. The home directory and the file system root are never
    treated as a checkout, even when they contain ``.git`` (as with a dotfiles repository).
    """
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    searched = []
    for base in (directory, *directory.parents):
        if base == home or base == base.parent:
            break
        searched.append(base)
        if (base / ".git").exists():
            return searched
    return [directory]


def _find_local_file(relative: PurePosixPath, start_dir: Path | str | None) -> Path | None:
    directory = Path(start_dir).expanduser().resolve() if start_dir is not None else _default_start_dir()
    if directory is None:
        return None
    if directory.is_file():
        directory = directory.parent
    for base in _search_dirs(directory):
        candidate = base.joinpath(*relative.parts)
        if candidate.is_file():
            return candidate
    return None


def _resolve_or_download(
    relative: PurePosixPath,
    *,
    cache_key_source: str,
    resolve_url,
    start_dir: Path | str | None,
    local: bool,
    cache_dir: Path | str | None,
    sha256: str | None,
    timeout: float,
    retries: int,
) -> Path:
    expected_sha256 = _normalize_sha256(sha256) if sha256 is not None else None

    if local:
        found = _find_local_file(relative, start_dir)
        if found is not None:
            if expected_sha256 is not None:
                actual = _file_sha256(found)
                if actual != expected_sha256:
                    raise ValueError(
                        f"SHA-256 mismatch for local file {found}: expected {expected_sha256}, got {actual}"
                    )
            return found

    cache_root = Path(cache_dir).expanduser().resolve() if cache_dir is not None else _default_cache_root()
    key = hashlib.sha256(cache_key_source.rstrip("/").encode()).hexdigest()[:16]
    cached = (cache_root / key).joinpath(*relative.parts)

    # local=False means "fetch from the remote": a cached copy is reused only when a pinned
    # sha256 proves it holds the expected bytes, since the remote file may have changed.
    if (
        cached.is_file()
        and (local or expected_sha256 is not None)
        and (expected_sha256 is None or _file_sha256(cached) == expected_sha256)
    ):
        return cached

    import urllib3

    url = resolve_url()
    retry = urllib3.Retry(
        total=None,
        connect=retries,
        read=retries,
        status=retries,
        other=retries,
        redirect=10,
    )
    response = urllib3.request("GET", url, timeout=timeout, retries=retry, preload_content=False)
    temporary: Path | None = None
    try:
        if response.status != 200:
            raise OSError(f"Cannot load {relative.as_posix()}: HTTP {response.status} from {url}")
        cached.parent.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256() if expected_sha256 is not None else None
        with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as download:
            temporary = Path(download.name)
            for chunk in response.stream(1024 * 1024):
                download.write(chunk)
                if hasher is not None:
                    hasher.update(chunk)
        if hasher is not None:
            actual = hasher.hexdigest()
            if actual != expected_sha256:
                raise ValueError(f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}")
        temporary.replace(cached)
    finally:
        response.release_conn()
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return cached


def repo_file(
    path: str | PurePosixPath,
    *,
    base_url: str,
    start_dir: Path | str | None = None,
    local: bool = True,
    cache_dir: Path | str | None = None,
    sha256: str | None = None,
    timeout: float = 30.0,
    retries: int = 2,
) -> Path:
    """Resolve a repository-relative file locally, or fetch and cache a copy over HTTP(S).

    When ``local=True`` (the default), a local file takes precedence over remote downloads.
    It is looked for in ``start_dir`` (or ``marimo.notebook_dir()`` / current working
    directory) and, inside a git checkout, in each parent directory up to the checkout root.
    Otherwise a cached download is reused, or the file is fetched from ``base_url``.

    Set ``local=False`` to ignore local copies and fetch from ``base_url``; a cached copy is
    then reused only when it matches ``sha256``. Downloads are cached in ``cache_dir`` or, by
    default, in a private per-user directory under the system temp directory. When fetching
    remotely, ``urllib3`` automatically selects its browser transport in Pyodide.
    """
    relative = relative_posix_path(path, label="repository-relative")
    normalized_base = _normalize_base_url(base_url)
    return _resolve_or_download(
        relative,
        cache_key_source=normalized_base,
        resolve_url=lambda: normalized_base + quote(relative.as_posix(), safe="/"),
        start_dir=start_dir,
        local=local,
        cache_dir=cache_dir,
        sha256=sha256,
        timeout=timeout,
        retries=retries,
    )


@dataclass(frozen=True)
class Repo:
    """A repository, GitHub repo, Figshare article, or HTTP directory resolved locally first.

    Examples:
        >>> bmc = Repo.github("BMClab/BMC", ref="master")
        >>> path = bmc.file("data/walk.trc")
        >>> wbds = Repo.figshare(5722711, version=2)
        >>> info = wbds.file("WBDSinfo.xlsx")
    """

    base_url: str
    start_dir: Path | None = None
    local: bool = True
    cache_dir: Path | None = None
    timeout: float = 30.0
    retries: int = 2
    _figshare: tuple[str, str | None] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", _normalize_base_url(self.base_url))
        if self.start_dir is not None:
            object.__setattr__(self, "start_dir", Path(self.start_dir).expanduser().resolve())
        if self.cache_dir is not None:
            object.__setattr__(self, "cache_dir", Path(self.cache_dir).expanduser().resolve())

    @classmethod
    def github(
        cls,
        repo: str,
        *,
        ref: str = "main",
        start_dir: Path | str | None = None,
        local: bool = True,
        cache_dir: Path | str | None = None,
        timeout: float = 30.0,
        retries: int = 2,
    ) -> Repo:
        """Create a Repo backed by ``raw.githubusercontent.com`` for ``owner/name`` at ``ref``."""
        raw_repo = repo.strip("/")
        parts = raw_repo.split("/") if raw_repo else []
        if len(parts) != 2 or any(not part or part == "." or ".." in part or "\\" in part for part in parts):
            raise ValueError(f"Expected GitHub repository as 'owner/name', got {repo!r}")
        ref_clean = str(ref).strip().strip("/")
        ref_parts = ref_clean.split("/") if ref_clean else []
        if not ref_parts or any(not part or part in (".", "..") for part in ref_parts) or "\\" in ref_clean:
            raise ValueError(f"Expected a valid git ref (branch, tag, or commit SHA), got {ref!r}")
        owner, name = parts
        base = (
            f"https://raw.githubusercontent.com/"
            f"{quote(owner, safe='')}/{quote(name, safe='')}/{quote(ref_clean, safe='/')}/"
        )
        return cls(
            base,
            start_dir=Path(start_dir) if start_dir is not None else None,
            local=local,
            cache_dir=Path(cache_dir) if cache_dir is not None else None,
            timeout=timeout,
            retries=retries,
        )

    @classmethod
    def figshare(
        cls,
        article: int | str,
        *,
        version: int | str | None = None,
        start_dir: Path | str | None = None,
        local: bool = True,
        cache_dir: Path | str | None = None,
        timeout: float = 30.0,
        retries: int = 2,
    ) -> Repo:
        """Create a Repo backed by a public Figshare article (optionally pinned to ``version``).

        Files are resolved by filename (e.g. ``"WBDSinfo.xlsx"``) via the Figshare v2 API,
        matching local downloads first and preserving filenames in the local cache.
        """
        article_id, version_id = _figshare.validate_article(article, version)
        return cls(
            _figshare.article_url(article_id, version_id),
            start_dir=Path(start_dir) if start_dir is not None else None,
            local=local,
            cache_dir=Path(cache_dir) if cache_dir is not None else None,
            timeout=timeout,
            retries=retries,
            _figshare=(article_id, version_id),
        )

    @cached_property
    def _figshare_files(self) -> dict[str, tuple[_figshare.FigshareFile, ...]]:
        assert self._figshare is not None
        article_id, version_id = self._figshare
        return _figshare.fetch_files(
            article_id,
            version_id,
            timeout=self.timeout,
            retries=self.retries,
        )

    def list_files(self) -> list[str]:
        """Return sorted remote filenames for API-backed sources such as Figshare."""
        if self._figshare is None:
            raise NotImplementedError(
                "list_files() is only supported for API-backed sources such as Figshare"
            )
        return sorted(self._figshare_files)

    def url(self, path: str | PurePosixPath) -> str:
        """Return the remote HTTP(S) URL for a repository-relative POSIX path."""
        relative = relative_posix_path(path, label="repository-relative")
        if self._figshare is not None:
            article_id, version_id = self._figshare
            entry = _figshare.find_file(
                self._figshare_files, relative.as_posix(), article=article_id, version=version_id
            )
            return entry.download_url
        return self.base_url + quote(relative.as_posix(), safe="/")

    def file(
        self,
        path: str | PurePosixPath,
        *,
        sha256: str | None = None,
        start_dir: Path | str | None = None,
        local: bool | None = None,
    ) -> Path:
        """Resolve a repository-relative file locally, or fetch and cache a copy.

        Lookup, caching, and ``local=False`` work as in :func:`repo_file`.
        """
        relative = relative_posix_path(path, label="repository-relative")
        return _resolve_or_download(
            relative,
            cache_key_source=self.base_url,
            resolve_url=lambda: self.url(relative),
            start_dir=self.start_dir if start_dir is None else start_dir,
            local=self.local if local is None else local,
            cache_dir=self.cache_dir,
            sha256=sha256,
            timeout=self.timeout,
            retries=self.retries,
        )
