"""Explicit, frozen source boundaries, enforced before model-visible material.

Identities are hashes so a forbidden reference does not itself disclose a target.
This is a source-access constraint, never an evidence relevance judgment.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote

from ..domain.contracts import FrameworkError

VERSION = "literature-boundary/v1"
FILE = "literature-boundary.json"


def identity_hashes(source):
    value = source.model_dump(mode="json") if hasattr(source, "model_dump") else dict(source)
    identities = set()
    title = " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", str(value.get("title") or "")).casefold()))
    if title:
        identities.add("title:" + title)
    external = value.get("externalIds") or {}
    if not isinstance(external, dict):
        raise FrameworkError("source_identity_invalid", "External identities must be a mapping")
    values = [str(value.get(k) or "") for k in ("doi", "arxiv_id", "paperId", "external_id", "url")]
    values.extend(str(v) for v in external.values())
    for raw in values:
        text = unquote(raw).strip().casefold()
        if not text:
            continue
        identities.add("identity:" + text)
        doi = re.search(r"10\.\d{4,9}/[^\s?#]+", text)
        if doi:
            identities.add("doi:" + doi.group(0).rstrip("./"))
        arxiv = re.search(r"(?:arxiv[:/]|abs/|pdf/|^)(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?(?:\.pdf)?(?:$|[?#/])", text)
        if arxiv:
            identities.add("arxiv:" + arxiv.group(1))
        s2 = re.search(r"(?:^|/)([0-9a-f]{40})(?:$|[?#])", text)
        if s2:
            identities.add("s2:" + s2.group(1))
    return sorted(hashlib.sha256(x.encode()).hexdigest() for x in identities)


def validate(value):
    if value is None:
        return None
    fields = {"protocol", "forbidden_identity_hashes", "cutoff_date", "seed_document_sha256s"}
    if not isinstance(value, dict) or set(value) != fields or value["protocol"] != VERSION:
        raise FrameworkError("source_boundary_invalid", "An exact supported source boundary is required")
    try:
        if date.fromisoformat(value["cutoff_date"]).isoformat() != value["cutoff_date"]:
            raise ValueError()
    except (ValueError, TypeError):
        raise FrameworkError("source_boundary_invalid", "A complete cutoff date is required") from None
    for name in ("forbidden_identity_hashes", "seed_document_sha256s"):
        items = value[name]
        if (not isinstance(items, list) or not items or len(items) != len(set(items))
                or any(not isinstance(s, str) or not re.fullmatch(r"[0-9a-f]{64}", s) for s in items)):
            raise FrameworkError("source_boundary_invalid", "Boundary identities must be unique SHA-256 values")
    return value


def for_workspace(workspace, conn=None):
    marker = Path(workspace) / FILE
    stored = validate(json.loads(marker.read_text())) if marker.is_file() else None
    if conn is not None:
        from ..execution.context import current_context
        context = current_context(conn)
        if context:
            from ..execution.service import RuntimeService
            config = RuntimeService(conn).get_execution(context["execution_id"])["config"]
            frozen = validate(config.get("literature_boundary"))
            if stored != frozen:
                raise FrameworkError("source_boundary_conflict", "Workspace boundary differs from the frozen execution")
    return stored


def rejection(source, boundary, *, seed_document=None, identity_only=False):
    if boundary is None:
        return None
    validate(boundary)
    value = source.model_dump(mode="json") if hasattr(source, "model_dump") else dict(source)
    if set(identity_hashes(value)) & set(boundary["forbidden_identity_hashes"]):
        return "forbidden_identity"
    if seed_document is not None:
        if hashlib.sha256(Path(seed_document).read_bytes()).hexdigest() in boundary["seed_document_sha256s"]:
            return None
        return "unbound_seed_document"
    if value.get("source") == "uploads" and value.get("external_id") in boundary["seed_document_sha256s"]:
        return None
    if identity_only:
        return None
    cutoff = date.fromisoformat(boundary["cutoff_date"])
    stamp = str(value.get("publication_date") or value.get("year") or "").strip()
    if re.fullmatch(r"\d{4}", stamp):
        if int(stamp) > cutoff.year:
            return "after_cutoff"
        return None
    if re.fullmatch(r"\d{4}-\d{2}", stamp):
        year_num, month_num = int(stamp[:4]), int(stamp[5:7])
        if not 1 <= month_num <= 12:
            return "publication_date_unknown"
        if (year_num, month_num) > (cutoff.year, cutoff.month):
            return "after_cutoff"
        return None
    try:
        published = date.fromisoformat(stamp)
    except ValueError:
        return "publication_date_unknown"
    if published > cutoff:
        return "after_cutoff"
    return None


def require_source(source, boundary, **kwargs):
    reason = rejection(source, boundary, **kwargs)
    if reason:
        raise FrameworkError("source_boundary_rejected", "Source excluded by frozen boundary: " + reason)


def filter_sources(sources, boundary):
    kept, excluded = [], []
    for source in sources:
        reason = rejection(source, boundary)
        if reason:
            excluded.append({"identity_hashes": identity_hashes(source), "reason": reason})
        else:
            kept.append(source)
    return kept, excluded


def filter_source_results(results, boundary):
    if boundary is None:
        return results
    safe = []
    for result in results:
        works, excluded = filter_sources(result.get('works', []), boundary)
        safe.append({**result, 'works':works, 'boundary_exclusions':excluded})
    return safe


def require_paper(conn, paper_id, boundary):
    if boundary is None:
        return
    paper = conn.execute("SELECT * FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
    if paper is None:
        raise FrameworkError("source_boundary_rejected", "No bound source for section extraction")
    paper = dict(paper)
    require_source({"title": paper["title"]}, boundary, identity_only=True)
    if paper["raw_sha256"] in boundary["seed_document_sha256s"]:
        return
    hits = conn.execute("SELECT * FROM scout_hits WHERE admitted_paper_id=?", (paper_id,)).fetchall()
    if any(rejection(dict(hit), boundary) is None for hit in hits):
        return
    # Targeted extraction happens before admission publishes admitted_paper_id.
    # Reuse the completed download's original job/event/byte binding; a matching
    # path or a merely similar title is never sufficient acquisition evidence.
    from .admission import downloaded_document
    receipts = conn.execute("SELECT payload FROM events WHERE kind='public_source_http_receipt' "
        "AND json_extract(payload,'$.content_sha256')=?", (paper['raw_sha256'],)).fetchall()
    for row in receipts:
        receipt = json.loads(row[0])
        hit = conn.execute('SELECT * FROM scout_hits WHERE hit_id=?', (receipt.get('hit_id'),)).fetchone()
        job = conn.execute('SELECT parent_job_id FROM jobs WHERE job_id=?', (receipt.get('job_id'),)).fetchone()
        if (hit and job and rejection(dict(hit), boundary) is None
                and downloaded_document(conn, dict(hit), job[0]) == paper['raw_sha256']):
            require_source({'url':receipt.get('final_url')}, boundary, identity_only=True)
            for hop in receipt.get('redirects', []):
                from urllib.parse import urljoin
                require_source({'url':urljoin(hop['url'], hop['location'])}, boundary, identity_only=True)
            return
    raise FrameworkError("source_boundary_rejected", "Parsed source lacks an eligible acquisition identity/date")
