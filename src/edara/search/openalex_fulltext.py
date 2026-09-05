from __future__ import annotations

import hashlib

import ipaddress

import time

import urllib.error

import urllib.parse

import urllib.request

from dataclasses import dataclass

from edara.network_policy import NetworkOperation, NetworkPolicy, resolve_proxy_route

from edara.search.arxiv_fulltext import DEFAULT_PDF_MAX_BYTES, MAX_PDF_BYTES

_READ_CHUNK_BYTES = 64 * 1024

class OpenAlexOaPdfError(Exception):
    """A normalized OpenAlex OA PDF validation or transport failure."""

    def __init__(self, category: str):
        super().__init__(category)
        self.category = category

@dataclass(frozen=True)
class OpenAlexOaPdfArtifact:
    """Validated OA PDF bytes and their retrieval provenance."""

    data: bytes
    source_url: str
    sha256: str
    size_bytes: int
    retrieval: str
    network_mode: str
    network_mode_source: str
    proxy_source: str
    media_type: str = "application/pdf"

def canonicalize_openalex_oa_pdf_url(pdf_url: str) -> str:
    """Validate an OpenAlex-provided public HTTPS PDF location.

    The location is provenance-bound by the caller to one OpenAlex work.  We
    still reject credentials, fragments, local/private IP literals, and unsafe
    schemes before opening it.  Query strings are retained because established
    repositories sometimes require them for a signed OA redirect.
    """

    try:
        parsed = urllib.parse.urlsplit(str(pdf_url or "").strip())
        port = parsed.port
    except (TypeError, ValueError) as error:
        raise OpenAlexOaPdfError("invalid_openalex_oa_pdf_url") from error
    if (
        parsed.scheme.casefold() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise OpenAlexOaPdfError("invalid_openalex_oa_pdf_url")
    host = parsed.hostname.casefold().rstrip(".")
    if host in {"localhost", "localhost.localdomain"}:
        raise OpenAlexOaPdfError("invalid_openalex_oa_pdf_url")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        raise OpenAlexOaPdfError("invalid_openalex_oa_pdf_url")
    netloc = host if port in (None, 443) else f"{host}:{port}"
    path = parsed.path or "/"
    return urllib.parse.urlunsplit(("https", netloc, path, parsed.query, ""))

class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        canonicalize_openalex_oa_pdf_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def fetch_openalex_oa_pdf(
    pdf_url: str,
    *,
    network_policy: NetworkPolicy,
    timeout: float = 30.0,
    max_bytes: int = DEFAULT_PDF_MAX_BYTES,
    request_transport=None,
) -> OpenAlexOaPdfArtifact:
    """Fetch a provider-declared OA PDF under the configured network policy."""

    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or not 1 <= max_bytes <= MAX_PDF_BYTES
    ):
        raise ValueError(f"max_bytes must be between 1 and {MAX_PDF_BYTES}")
    request_url = canonicalize_openalex_oa_pdf_url(pdf_url)
    network_policy.require_live(NetworkOperation.LITERATURE_FULLTEXT_FETCH)
    route = resolve_proxy_route(
        network_policy, request_url, NetworkOperation.LITERATURE_FULLTEXT_FETCH
    )
    handlers: list[object] = [_ValidatedRedirectHandler()]
    if route.url:
        handlers.append(
            urllib.request.ProxyHandler({"http": route.url, "https": route.url})
        )
    opener = urllib.request.build_opener(*handlers)
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                request_url,
                headers={
                    "User-Agent": "E-DARA/2.0",
                    "Accept": "application/pdf",
                },
            )
            opened = (opener.open(request, timeout=timeout) if request_transport is None else
                      request_transport.open(opener, request, timeout=timeout, max_bytes=max_bytes))
            with opened as response:
                final_url = canonicalize_openalex_oa_pdf_url(response.geturl())
                media_type = str(response.headers.get_content_type()).casefold()
                if media_type != "application/pdf":
                    raise OpenAlexOaPdfError("invalid_pdf_mime")
                declared_size = response.headers.get("Content-Length")
                if declared_size is not None:
                    try:
                        if int(declared_size) > max_bytes:
                            raise OpenAlexOaPdfError("pdf_too_large")
                    except ValueError as error:
                        raise OpenAlexOaPdfError("invalid_content_length") from error
                data, digest = _stream_pdf(
                    response,
                    max_bytes,
                    deadline=time.monotonic() + timeout,
                )
            return OpenAlexOaPdfArtifact(
                data=data,
                source_url=final_url,
                sha256=digest,
                size_bytes=len(data),
                retrieval="live_openalex_oa_location",
                network_mode=network_policy.mode.value,
                network_mode_source=network_policy.mode_source,
                proxy_source=route.source,
            )
        except OpenAlexOaPdfError:
            raise
        except urllib.error.HTTPError as error:
            if error.code in {429, 500, 502, 503, 504} and attempt < 2:
                time.sleep(2**attempt)
                continue
            raise OpenAlexOaPdfError(
                "proxy_auth_error" if error.code == 407 else "provider_error"
            ) from error
        except (TimeoutError, OSError, urllib.error.URLError) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            category = "timeout" if isinstance(reason, TimeoutError) else "provider_error"
            if category == "timeout" and attempt < 2:
                time.sleep(2**attempt)
                continue
            raise OpenAlexOaPdfError(category) from error
    raise OpenAlexOaPdfError("provider_error")

def _stream_pdf(
    response, max_bytes: int, *, deadline: float | None = None
) -> tuple[bytes, str]:
    """Read an OA PDF within both its byte cap and overall request deadline."""

    chunks: list[bytes] = []
    total = 0
    digest = hashlib.sha256()
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("pdf_stream_timeout")
        chunk = response.read(_READ_CHUNK_BYTES)
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("pdf_stream_timeout")
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise OpenAlexOaPdfError("pdf_too_large")
        digest.update(chunk)
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data.startswith(b"%PDF-"):
        raise OpenAlexOaPdfError("invalid_pdf_content")
    return data, digest.hexdigest()
