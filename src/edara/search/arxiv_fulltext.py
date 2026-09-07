from __future__ import annotations

import hashlib

import io

import json

import math

import os

import re

import tempfile

import time

import urllib.error

import urllib.parse

import urllib.request
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

from dataclasses import dataclass

from pathlib import Path

from edara.errors import ArtifactValidationError, SearchAPIError

from edara.network_policy import NetworkMode, NetworkOperation, NetworkPolicy, resolve_proxy_route

from edara.path_utils import filesystem_path as _filesystem_path

DEFAULT_PDF_MAX_BYTES = 64 * 1024 * 1024

MAX_PDF_BYTES = 512 * 1024 * 1024

_READ_CHUNK_BYTES = 64 * 1024

_CACHE_SCHEMA = "edara.arxiv-pdf-cache/v1"

_NEW_ARXIV_ID = r"\d{4}\.\d{4,5}"

_LEGACY_ARXIV_ID = r"[A-Za-z][A-Za-z0-9.-]*/\d{7}"

_ARXIV_ID_RE = re.compile(
    rf"^(?P<base>(?:{_NEW_ARXIV_ID}|{_LEGACY_ARXIV_ID}))"
    r"(?P<version>v[1-9]\d*)?$"
)

class ArxivPdfError(SearchAPIError):
    """A normalized arXiv PDF validation, cache, or transport failure."""

    def __init__(self, category: str, *, http_status: int | None = None,
                 retry_after: str | None = None, phase: str | None = None):
        super().__init__(category)
        self.category = category
        self.http_status = http_status
        self.retry_after = retry_after
        self.phase = phase


def _retry_seconds(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            moment = parsedate_to_datetime(value)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            seconds = (moment - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds)

@dataclass(frozen=True)
class ArxivPdfArtifact:
    """A validated PDF and the provenance needed by downstream stages."""

    data: bytes
    source_url: str
    sha256: str
    size_bytes: int
    retrieval: str
    network_mode: str
    network_mode_source: str
    proxy_source: str
    media_type: str = "application/pdf"
    arxiv_id: str = ""

def normalize_arxiv_id(arxiv_id: str) -> str:
    """Return a validated modern or legacy arXiv identifier."""

    value = str(arxiv_id or "").strip()
    if not _ARXIV_ID_RE.fullmatch(value):
        raise ArxivPdfError("invalid_arxiv_id")
    return value

def canonical_arxiv_work_id(arxiv_id: str) -> str:
    """Return the version-independent identity of an arXiv work."""

    value = normalize_arxiv_id(arxiv_id)
    match = _ARXIV_ID_RE.fullmatch(value)
    if match is None:  # Defensive: normalize_arxiv_id already validated it.
        raise ArxivPdfError("invalid_arxiv_id")
    return match.group("base")

def canonicalize_arxiv_pdf_url(arxiv_id: str, pdf_url: str = "") -> str:
    """Validate and canonicalize an arxiv.org PDF URL for ``arxiv_id``.

    The canonical form is HTTPS, has no query or fragment, and omits the
    optional ``.pdf`` suffix used by some clients.
    """

    expected_id = normalize_arxiv_id(arxiv_id)
    candidate = str(pdf_url or "").strip()
    if not candidate:
        return f"https://arxiv.org/pdf/{expected_id}"

    try:
        parsed = urllib.parse.urlsplit(candidate)
        port = parsed.port
    except (TypeError, ValueError) as error:
        raise ArxivPdfError("invalid_arxiv_pdf_url") from error
    if (
        parsed.scheme.casefold() != "https"
        or parsed.hostname is None
        or parsed.hostname.casefold() != "arxiv.org"
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.query
        or parsed.fragment
        or parsed.netloc.casefold() != "arxiv.org"
        or urllib.parse.unquote(parsed.path) != parsed.path
    ):
        raise ArxivPdfError("invalid_arxiv_pdf_url")

    prefix = "/pdf/"
    if not parsed.path.startswith(prefix):
        raise ArxivPdfError("invalid_arxiv_pdf_url")
    url_id = parsed.path[len(prefix):]
    if url_id.endswith(".pdf"):
        url_id = url_id[:-4]
    url_id = normalize_arxiv_id(url_id)
    if not _identifiers_match(expected_id, url_id):
        raise ArxivPdfError("invalid_arxiv_pdf_url")
    return f"https://arxiv.org/pdf/{url_id}"

def fetch_arxiv_pdf(
    arxiv_id: str,
    pdf_url: str = "",
    *,
    network_policy: NetworkPolicy,
    cache_root: str | Path | None = None,
    timeout: float = 30.0,
    max_bytes: int = DEFAULT_PDF_MAX_BYTES,
    request_transport=None,
) -> ArxivPdfArtifact:
    """Fetch a validated arXiv PDF under the supplied network policy."""

    normalized_id = normalize_arxiv_id(arxiv_id)
    request_url = canonicalize_arxiv_pdf_url(normalized_id, pdf_url)
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or max_bytes <= 0
        or max_bytes > MAX_PDF_BYTES
    ):
        raise ValueError(f"max_bytes must be between 1 and {MAX_PDF_BYTES}")

    if network_policy.cache_read and cache_root is not None:
        try:
            return _read_cache(
                Path(cache_root),
                normalized_id,
                request_url,
                network_policy,
                max_bytes,
            )
        except ArxivPdfError:
            if network_policy.mode is NetworkMode.OFFLINE:
                raise
    elif network_policy.mode is NetworkMode.OFFLINE:
        raise ArxivPdfError("cache_miss")

    network_policy.require_live(NetworkOperation.LITERATURE_FULLTEXT_FETCH)
    for attempt in range(3):
        phase = "response_open"
        try:
            options = {} if request_transport is None else {'request_transport':request_transport, 'max_bytes':max_bytes}
            response, proxy_source = _open_live(network_policy, normalized_id, request_url, timeout, **options)
            with response:
                final_url = canonicalize_arxiv_pdf_url(
                    normalized_id,
                    _response_url(response, request_url),
                )
                media_type = _response_media_type(response)
                if media_type != "application/pdf":
                    raise ArxivPdfError("invalid_pdf_mime")
                declared_size = _declared_size(response)
                if declared_size is not None and declared_size > max_bytes:
                    raise ArxivPdfError("pdf_too_large")
                phase = "response_body"
                data, digest = _stream_pdf(
                    response,
                    max_bytes,
                    deadline=time.monotonic() + timeout,
                )
                if declared_size is not None and len(data) != declared_size:
                    raise ArxivPdfError("invalid_content_length")
            break
        except ArxivPdfError:
            raise
        except urllib.error.HTTPError as error:
            retry_after = error.headers.get("Retry-After") if error.headers is not None else None
            delay = _retry_seconds(retry_after)
            if error.code in {429, 500, 502, 503, 504} and attempt < 2 and (
                    delay is None or delay <= timeout):
                time.sleep(max(float(2 ** attempt), delay or 0.0))
                continue
            category = {401: "authentication_required", 403: "provider_forbidden",
                        407: "proxy_auth_error", 429: "rate_limited"}.get(
                            error.code, "provider_server_error" if error.code >= 500 else "provider_error")
            raise ArxivPdfError(category, http_status=error.code,
                                retry_after=retry_after, phase="response_headers") from error
        except (TimeoutError, OSError, urllib.error.URLError) as error:
            reason = (
                error.reason if isinstance(error, urllib.error.URLError) else error
            )
            category = (
                "timeout" if isinstance(reason, TimeoutError) else "provider_error"
            )
            if category == "timeout" and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise ArxivPdfError(category, phase=phase) from error
        except ArtifactValidationError:
            raise
        except Exception as error:
            category = getattr(error, "category", "provider_error")
            if category not in {"policy_denied", "proxy_error"}:
                category = "provider_error"
            raise ArxivPdfError(category) from error

    artifact = ArxivPdfArtifact(
        data=data,
        source_url=final_url,
        sha256=digest,
        size_bytes=len(data),
        retrieval="live",
        network_mode=network_policy.mode.value,
        network_mode_source=network_policy.mode_source,
        proxy_source=proxy_source,
        media_type="application/pdf",
        arxiv_id=normalized_id,
    )
    if network_policy.cache_write and cache_root is not None:
        _write_cache(Path(cache_root), request_url, artifact)
    return artifact

def _identifiers_match(expected: str, candidate: str) -> bool:
    expected_match = _ARXIV_ID_RE.fullmatch(expected)
    candidate_match = _ARXIV_ID_RE.fullmatch(candidate)
    if expected_match is None or candidate_match is None:
        return False
    if expected_match.group("base") != candidate_match.group("base"):
        return False
    expected_version = expected_match.group("version")
    return expected_version is None or expected_version == candidate_match.group("version")

class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, arxiv_id: str):
        super().__init__()
        self.arxiv_id = arxiv_id

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        canonicalize_arxiv_pdf_url(self.arxiv_id, newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def _open_live(
    policy: NetworkPolicy,
    arxiv_id: str,
    url: str,
    timeout: float,
    *, request_transport=None, max_bytes=DEFAULT_PDF_MAX_BYTES,
):
    route = resolve_proxy_route(
        policy,
        url,
        NetworkOperation.LITERATURE_FULLTEXT_FETCH,
    )
    proxy_handler = urllib.request.ProxyHandler(
        {} if route.url is None else {"http": route.url, "https": route.url}
    )
    opener = urllib.request.build_opener(
        proxy_handler,
        _ValidatedRedirectHandler(arxiv_id),
    )
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/pdf",
            "Accept-Encoding": "identity",
            "User-Agent": "E-DARA/1.0 (Academic Research Agent)",
        },
    )
    response = (opener.open(request, timeout=timeout) if request_transport is None else
                request_transport.open(opener, request, timeout=timeout, max_bytes=max_bytes))
    return response, route.source

def _response_url(response, fallback: str) -> str:
    geturl = getattr(response, "geturl", None)
    return str(geturl() if callable(geturl) else fallback)

def _response_media_type(response) -> str:
    headers = getattr(response, "headers", None)
    value = headers.get("Content-Type", "") if headers is not None else ""
    return str(value).partition(";")[0].strip().casefold()

def _declared_size(response) -> int | None:
    headers = getattr(response, "headers", None)
    value = headers.get("Content-Length") if headers is not None else None
    if value in {None, ""}:
        return None
    try:
        size = int(value)
    except (TypeError, ValueError) as error:
        raise ArxivPdfError("invalid_content_length") from error
    if size < 0:
        raise ArxivPdfError("invalid_content_length")
    return size

def _stream_pdf(
    response, max_bytes: int, *, deadline: float | None = None
) -> tuple[bytes, str]:
    """Read a bounded PDF without letting a slow stream evade its timeout."""

    output = io.BytesIO()
    digest = hashlib.sha256()
    size = 0
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("pdf_stream_timeout")
        chunk = response.read(min(_READ_CHUNK_BYTES, max_bytes - size + 1))
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("pdf_stream_timeout")
        if not chunk:
            break
        if not isinstance(chunk, bytes):
            raise ArxivPdfError("invalid_pdf")
        size += len(chunk)
        if size > max_bytes:
            raise ArxivPdfError("pdf_too_large")
        output.write(chunk)
        digest.update(chunk)
    data = output.getvalue()
    if not data.startswith(b"%PDF-"):
        raise ArxivPdfError("invalid_pdf_header")
    return data, digest.hexdigest()

def _cache_paths(cache_root: Path, request_url: str) -> tuple[Path, Path]:
    root = cache_root.resolve()
    base = (root / "arxiv" / "pdf").resolve(strict=False)
    _require_within(root, base)
    request_hash = hashlib.sha256(request_url.encode("utf-8")).hexdigest()
    return base, base / "requests" / f"{request_hash}.json"

def _read_cache(
    cache_root: Path,
    arxiv_id: str,
    request_url: str,
    policy: NetworkPolicy,
    max_bytes: int,
) -> ArxivPdfArtifact:
    base, metadata_path = _cache_paths(cache_root, request_url)
    _require_within(base, metadata_path.resolve(strict=False))
    if not metadata_path.is_file():
        raise ArxivPdfError("cache_miss")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ArxivPdfError("cache_invalid") from error
    required = {
        "schema_version",
        "arxiv_id",
        "request_url",
        "source_url",
        "sha256",
        "size_bytes",
        "media_type",
        "fetched_at",
        "proxy_source",
        "blob",
    }
    if not isinstance(metadata, dict) or set(metadata) != required:
        raise ArxivPdfError("cache_invalid")
    try:
        fetched_at = float(metadata["fetched_at"])
        now = time.time()
    except (TypeError, ValueError) as error:
        raise ArxivPdfError("cache_invalid") from error
    if (
        not math.isfinite(fetched_at)
        or fetched_at > now
        or fetched_at + policy.cache_max_age_seconds <= now
    ):
        raise ArxivPdfError("cache_stale")
    if (
        metadata["schema_version"] != _CACHE_SCHEMA
        or metadata["arxiv_id"] != arxiv_id
        or metadata["request_url"] != request_url
        or metadata["media_type"] != "application/pdf"
        or not isinstance(metadata["proxy_source"], str)
        or not isinstance(metadata["sha256"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", metadata["sha256"])
        or isinstance(metadata["size_bytes"], bool)
        or not isinstance(metadata["size_bytes"], int)
        or metadata["size_bytes"] < 5
        or metadata["size_bytes"] > max_bytes
    ):
        raise ArxivPdfError("cache_invalid")
    source_url = canonicalize_arxiv_pdf_url(arxiv_id, metadata["source_url"])
    expected_blob = f"blobs/{metadata['sha256']}.pdf"
    if metadata["blob"] != expected_blob:
        raise ArxivPdfError("cache_invalid")
    blob_path = (base / expected_blob).resolve(strict=False)
    _require_within(base, blob_path)
    try:
        if blob_path.stat().st_size != metadata["size_bytes"]:
            raise ArxivPdfError("cache_invalid")
        data = blob_path.read_bytes()
    except ArxivPdfError:
        raise
    except OSError as error:
        raise ArxivPdfError("cache_invalid") from error
    if (
        len(data) != metadata["size_bytes"]
        or not data.startswith(b"%PDF-")
        or hashlib.sha256(data).hexdigest() != metadata["sha256"]
    ):
        raise ArxivPdfError("cache_invalid")
    return ArxivPdfArtifact(
        data=data,
        source_url=source_url,
        sha256=metadata["sha256"],
        size_bytes=len(data),
        retrieval="cache",
        network_mode=policy.mode.value,
        network_mode_source=policy.mode_source,
        proxy_source=metadata["proxy_source"],
        media_type="application/pdf",
        arxiv_id=arxiv_id,
    )

def _write_cache(
    cache_root: Path,
    request_url: str,
    artifact: ArxivPdfArtifact,
) -> None:
    base, metadata_path = _cache_paths(cache_root, request_url)
    blob_path = (base / "blobs" / f"{artifact.sha256}.pdf").resolve(strict=False)
    _require_within(base, blob_path)
    _require_within(base, metadata_path.resolve(strict=False))
    metadata = {
        "schema_version": _CACHE_SCHEMA,
        "arxiv_id": artifact.arxiv_id,
        "request_url": request_url,
        "source_url": artifact.source_url,
        "sha256": artifact.sha256,
        "size_bytes": artifact.size_bytes,
        "media_type": artifact.media_type,
        "fetched_at": time.time(),
        "proxy_source": artifact.proxy_source,
        "blob": f"blobs/{artifact.sha256}.pdf",
    }
    try:
        _atomic_write(blob_path, artifact.data)
        encoded = (json.dumps(metadata, sort_keys=True) + "\n").encode("utf-8")
        _atomic_write(metadata_path, encoded)
    except OSError as error:
        raise ArxivPdfError("cache_invalid") from error

def _atomic_write(path: Path, data: bytes) -> None:
    os.makedirs(_filesystem_path(path.parent), exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=_filesystem_path(path.parent),
            prefix=".arxiv-pdf-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(
            _filesystem_path(temporary_path),
            _filesystem_path(path),
        )
    except OSError:
        if temporary_path is not None:
            try:
                os.unlink(_filesystem_path(temporary_path))
            except OSError:
                pass
        raise

def _require_within(root: Path, path: Path) -> None:
    if path != root and root not in path.parents:
        raise ArxivPdfError("cache_invalid")

__all__ = [
    "ArxivPdfArtifact",
    "ArxivPdfError",
    "DEFAULT_PDF_MAX_BYTES",
    "MAX_PDF_BYTES",
    "canonical_arxiv_work_id",
    "canonicalize_arxiv_pdf_url",
    "fetch_arxiv_pdf",
    "normalize_arxiv_id",
]
