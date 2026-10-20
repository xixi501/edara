"""Explicit arXiv/Crossref GET transports with preserved unparsed HTTP facts.

The shared call boundary owns identity, resource claims and provider spacing.
This module neither retries nor maintains another persistent request queue.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from ..domain.contracts import FrameworkError
from ..domain.live import RetrievalPolicy
from ..domain.science import SourceCandidate
from .literature import normalize_arxiv, normalize_doi, normalize_search


MAX_METADATA_BYTES = 4 * 1024 * 1024
HEADERS = {"Accept-Encoding": "identity", "User-Agent": "E-DARA-framework-live/1"}


def identity_hashes(candidate):
    candidate = SourceCandidate.model_validate(candidate)
    identities = {"title:" + " ".join(candidate.title.casefold().split())}
    if candidate.doi:
        identities.add("doi:" + normalize_doi(candidate.doi))
    if candidate.arxiv_id:
        identity, _ = normalize_arxiv(candidate.arxiv_id)
        identities.add("arxiv:" + identity.casefold())
    return frozenset(hashlib.sha256(value.encode("utf-8")).hexdigest() for value in identities)


def authorized_candidates(policy, provider, raw):
    """The repository uses this same pure projection before any model delivery."""
    policy = RetrievalPolicy.model_validate(policy)
    blocked = set(policy.forbidden_identity_hashes)
    return tuple(candidate for candidate in normalize_search(provider, raw)
                 if not blocked.intersection(identity_hashes(candidate)))


def _public_url(url, allowed_hosts):
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except (TypeError, ValueError) as error:
        raise FrameworkError("fetch_denied", "Malformed source-bound public URL") from error
    host = (parsed.hostname or "").casefold().rstrip(".")
    if (parsed.scheme != "https" or not host or host not in allowed_hosts or port not in {None, 443}
            or parsed.username is not None or parsed.password is not None or parsed.fragment):
        raise FrameworkError("fetch_denied", "Source URL or redirect is outside the explicit public host grant")
    if host in {"localhost", "localhost.localdomain"}:
        raise FrameworkError("fetch_denied", "Local destinations cannot receive literature fetches")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise FrameworkError("fetch_denied", "Nonpublic addresses cannot receive literature fetches")
    return url


def _arxiv_query(query):
    # Model text is a query, not provider-specific executable query syntax.
    pieces = re.findall(r'"([^"]+)"|(\S+)', query)
    terms = [quoted or word for quoted, word in pieces]
    if not terms or len(terms) > 64:
        raise FrameworkError("search_denied", "Search requires one bounded explicit query")
    return " AND ".join("all:" + json.dumps(term, ensure_ascii=False) for term in terms)


def search_url(policy, provider, query):
    if provider not in policy.providers or not isinstance(query, str) or not query.strip() or len(query) > 2048:
        raise FrameworkError("search_denied", "Search provider or query is outside the frozen retrieval contract")
    if provider == "arxiv":
        return "https://export.arxiv.org/api/query?" + urlencode({"search_query": _arxiv_query(query),
            "start": 0, "max_results": policy.max_candidates, "sortBy": "relevance", "sortOrder": "descending"})
    parameters = {"query.bibliographic": query, "rows": policy.max_candidates}
    if policy.contact:
        parameters["mailto"] = policy.contact
    return "https://api.crossref.org/works?" + urlencode(parameters)


class ClosedPublicGet(FrameworkError):
    """Raised only after the client's async context successfully closes."""
    def __init__(self, url, exception_class):
        super().__init__("outcome_unknown", "Literature response unavailable after request: " + exception_class)
        self.proof = {"rule": "closed-free-public-get/v1", "method": "GET", "urls": [url],
            "authenticated": False, "local_transport_closed": True, "exception_class": exception_class}


class LiveLiteratureTransport:
    cost_microusd = 0

    def __init__(self, policy: RetrievalPolicy):
        self.policy = RetrievalPolicy.model_validate(policy)
        if any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in self.policy.forbidden_identity_hashes):
            raise FrameworkError("invalid_retrieval_policy", "Forbidden source identities need canonical SHA256 values")

    async def _get(self, url, limit):
        """One actual request. Decoding and normalization happen after capture."""
        transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        headers = dict(HEADERS)
        if self.policy.contact:
            headers["User-Agent"] += " (mailto:" + self.policy.contact + ")"
        failure = None
        try:
            async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=60) as client:
                try:
                    async with client.stream("GET", url, headers=headers) as response:
                        chunks, length = [], 0
                        diagnostic = None
                        async for chunk in response.aiter_raw():
                            if length + len(chunk) > limit:
                                chunks.append(chunk[:max(0, limit - length)])
                                diagnostic = "response_size_limit"
                                break
                            chunks.append(chunk)
                            length += len(chunk)
                        body = b"".join(chunks)
                        return {"request": {"method": "GET", "url": url, "headers": headers},
                                "status_code": response.status_code,
                                "headers": {key: value for key, value in response.headers.items()
                                            if key.casefold() not in {"authorization", "proxy-authorization", "cookie", "set-cookie"}},
                                "body_base64": base64.b64encode(body).decode("ascii"),
                                "body_complete": diagnostic is None, "diagnostic": diagnostic}
                except httpx.HTTPError as error:
                    failure = type(error).__name__
        except httpx.HTTPError as error:
            # Closing itself failed: do not attest that the local connection ended.
            raise FrameworkError("outcome_unknown", "Literature response unavailable after request: " + type(error).__name__) from error
        if failure is not None:
            raise ClosedPublicGet(url, failure)

    async def search(self, provider, query):
        url = search_url(self.policy, provider, query)
        http = await self._get(url, MAX_METADATA_BYTES)
        raw, diagnostic = None, http["diagnostic"]
        if not 200 <= http["status_code"] < 300:
            diagnostic = "http_status_" + str(http["status_code"])
        elif diagnostic is None:
            try:
                text = base64.b64decode(http["body_base64"]).decode("utf-8")
                raw = text if provider == "arxiv" else json.loads(text)
            except (ValueError, UnicodeDecodeError):
                diagnostic = "invalid_search_encoding_or_json"
        candidates, diagnostic_detail = [], None
        if raw is not None:
            try:
                candidates = [c.model_dump(mode="json") for c in authorized_candidates(self.policy, provider, raw)]
            except FrameworkError as error:
                diagnostic = error.code
                diagnostic_detail = str(error)
        payload = {"provider": provider, "query": query, "raw": raw,
                   "authorized_candidates": candidates, "diagnostic": diagnostic}
        if diagnostic_detail is not None:
            payload["diagnostic_detail"] = diagnostic_detail
        return {"payload": payload,
                "raw_http": [http], "cost_microusd": 0}

    async def fetch(self, source_id, url):
        allowed = {host.casefold().rstrip(".") for host in self.policy.allowed_pdf_hosts}
        _public_url(url, allowed)
        parsed = urlsplit(url)
        if parsed.hostname in {"arxiv.org", "export.arxiv.org"} and parsed.path.startswith("/pdf/"):
            identity, _ = normalize_arxiv(parsed.path.removeprefix("/pdf/"))
            fingerprint = hashlib.sha256(("arxiv:" + identity.casefold()).encode("utf-8")).hexdigest()
            if fingerprint in self.policy.forbidden_identity_hashes:
                raise FrameworkError("source_denied", "Source identity is excluded from this run's scientific materials")
        current, redirects, exchanges = url, [], []
        failure = None
        for _ in range(6):
            try:
                http = await self._get(current, self.policy.max_pdf_bytes)
            except ClosedPublicGet as error:
                error.proof["urls"] = [exchange["request"]["url"] for exchange in exchanges] + [current]
                error.proof["completed_exchanges"] = exchanges
                raise
            exchanges.append(http)
            if http["diagnostic"]:
                failure = http["diagnostic"]; break
            if http["status_code"] in {301, 302, 303, 307, 308}:
                location = http["headers"].get("location")
                if not location:
                    failure = "redirect_without_location"; break
                target = urljoin(current, location)
                try:
                    _public_url(target, allowed)
                except FrameworkError:
                    failure = "redirect_outside_source_grant"; break
                if target in [url, *redirects]:
                    failure = "redirect_cycle"; break
                redirects.append(target)
                current = target
                continue
            if not 200 <= http["status_code"] < 300:
                failure = "http_status_" + str(http["status_code"])
            break
        else:
            failure = "redirect_limit"
        last = exchanges[-1]
        body = base64.b64decode(last["body_base64"])
        media_type = last["headers"].get("content-type", "")
        if failure is None and (media_type.split(";", 1)[0].strip().casefold() != "application/pdf"
                or not body.startswith(b"%PDF-") or b"%%EOF" not in body[-2048:]):
            failure = "invalid_pdf_response"
        payload = {"source_id": source_id, "requested_url": url, "final_url": current,
            "redirects": redirects, "content_type": media_type, "body_base64": last["body_base64"],
            "sha256": hashlib.sha256(body).hexdigest(), "status": "fetch_failed" if failure else "ok"}
        if failure:
            payload["error"] = failure
        return {"payload": payload, "raw_http": exchanges, "cost_microusd": 0}
