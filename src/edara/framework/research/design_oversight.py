"""Native design oversight; facts and scientific judgments retain their owners."""
from __future__ import annotations

import json
from typing import Literal

from .store import has_table
from ..domain.contracts import FrameworkError

PROTOCOL = "research-design/v1"
EXPLORATORY = "research-design/v2"
CONDITIONAL = "research-design/v3"
GROUNDED = "research-design/v4"
PROTOCOLS = (PROTOCOL, EXPLORATORY, CONDITIONAL, GROUNDED)
EXPLORATORY_PROTOCOLS = (EXPLORATORY, CONDITIONAL, GROUNDED)
CONDITIONAL_PROTOCOLS = (CONDITIONAL, GROUNDED)
NOVELTY_CRITERION = "contribution_novelty"

NoveltyGroundingState = Literal["VERIFIED_NOVEL", "UNVERIFIED_EXHAUSTION", "DUPLICATE_FOUND"]


def is_oversight(value):
    return value in PROTOCOLS


def is_exploratory(value):
    return value in EXPLORATORY_PROTOCOLS


def is_conditional(value):
    return value in CONDITIONAL_PROTOCOLS


def _active_mandate(conn) -> dict:
    if has_table(conn, "research_commands"):
        from ..policy import research_rounds
        active_round = research_rounds.active_id(conn)
        scope = research_rounds.scope_id(conn) if active_round is not None else None
        for cmd in conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='research_mandate' ORDER BY rowid DESC"
        ):
            try:
                data = json.loads(cmd["result_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if active_round is not None and data.get("round_id") != scope:
                continue
            return data
    if has_table(conn, "policy_science_mandates"):
        from ..experiments.responsibility import read_mandate
        return read_mandate(conn) or {}
    return {}


def protocol(conn):
    mandate = _active_mandate(conn)
    return (mandate.get("idea_portfolio") or {}).get("oversight_protocol")


def routing_protocol(conn):
    mandate = _active_mandate(conn)
    oversight = (mandate.get('idea_portfolio') or {}).get('oversight_protocol')
    if oversight in CONDITIONAL_PROTOCOLS:
        return 'design-repair-routing/v4'
    if oversight == EXPLORATORY:
        return 'design-repair-routing/v3'
    supervised = (mandate.get('idea_portfolio') or {}).get('supervision_protocol') in {'bounded-design/v1', 'bounded-design/v2'}
    return 'design-repair-routing/v2' if supervised else 'design-repair-routing/v1'


def enabled(conn):
    return is_oversight(protocol(conn))


def novelty_review(assessment):
    """Read the exact independent Review, never the author's own novelty claim."""
    votes = (assessment.get('items', {}).get(NOVELTY_CRITERION) or {}).get('votes', [])
    if not assessment.get('review_completed') or not votes:
        return 'unconfirmed'
    if any(v['verdict'] == 'misaligned' for v in votes):
        return 'duplicate'
    return 'contrast_supported' if all(v['verdict'] == 'pass' for v in votes) else 'unconfirmed'


def novelty_sources(packet):
    return {entry['evidence_id'] for entry in packet.get('evidence', []) if entry.get('paper_id')}


def require_contrast(research, version_id):
    if not enabled(research.conn):
        return
    from .candidate_comparison import project_status
    status = project_status(research.conn, research, _active_mandate(research.conn) or None,
                            research.snapshot()["artifacts"])
    if not status or version_id not in status["eligible_version_ids"]:
        raise FrameworkError("novelty_contrast_required",
                             "Method requires an independently qualified Idea and current comparison authorization")


def handoff(value, packet):
    """An author may request input without inventing a replacement artifact."""
    if (set(value) != {"base_version_id", "needs_policy", "reason"}
            or value.get("base_version_id") != packet.get("base_version_id")
            or value.get("needs_policy") not in {"evidence_needed", "scope_change", "scientific_choice", "declined"}
            or not isinstance(value.get("reason"), str) or len(value["reason"].strip()) < 3):
        raise FrameworkError("author_handoff_invalid", "Handoff must retain its exact target and state the missing input")
    return value


def novelty_search_count(conn, lineage_id, exclude_job=None):
    """Count original allocated searches across versions; attempts share their slot."""
    import json
    if not has_table(conn, 'policy_steps'):
        return 0
    # Slots belong to Policy action jobs. Dispatchers introduce child jobs;
    # exclude their owning action too, without allocating a new retry slot.
    excluded = {exclude_job} if exclude_job else set()
    current = exclude_job
    while current and has_table(conn, 'jobs'):
        parent = conn.execute('SELECT parent_job_id FROM jobs WHERE job_id=?', (current,)).fetchone()
        current = parent[0] if parent else None
        if current in excluded:
            break
        excluded.add(current)
    slots = set()
    for row in conn.execute("SELECT action_job_id,decision_json,step_id FROM policy_steps WHERE action='seek_evidence'"):
        if row[0] in excluded:
            continue
        decision = json.loads(row[1] or '{}')
        if (decision.get('parameters') or {}).get('novelty_lineage_id') == lineage_id:
            slots.add(row[0] or row[2])
    return len(slots)


def require_novelty_search(research, parameters, job=None):
    identity = parameters.get('novelty_version_id')
    if not identity:
        return
    if not enabled(research.conn):
        raise FrameworkError('novelty_search_unauthorized', 'Novelty search requires frozen design oversight')
    version = research.get_version(identity)
    if (not version or version['kind'] != 'idea'
            or research.head(version['artifact_id'])['version_id'] != identity
            or version['lineage_id'] != parameters.get('novelty_lineage_id')):
        raise FrameworkError('novelty_search_stale', 'Novelty search must bind the current Idea lineage')
    if novelty_search_count(research.conn, version['lineage_id'], job) >= 2:
        raise FrameworkError('novelty_search_exhausted', 'This lineage used its two novelty-search rounds')


def supplementary_admitted_paper_ids(conn) -> set[str]:
    """Return current-round admitted paper_ids with accepted evidence excluding uploaded seed files."""
    if not has_table(conn, "papers") or not has_table(conn, "evidence"):
        return set()
    from ..policy import research_rounds
    from ..policy.materials import staged_documents
    upload_hashes: set[str] = set()
    for doc in research_rounds.carried_materials(conn).get("documents", []):
        if isinstance(doc, dict) and doc.get("document_sha256"):
            upload_hashes.add(doc["document_sha256"])
    for doc in research_rounds.original_inputs(conn):
        if isinstance(doc, dict) and doc.get("document_sha256"):
            upload_hashes.add(doc["document_sha256"])
    try:
        for doc in staged_documents(conn):
            if isinstance(doc, dict) and doc.get("document_sha256"):
                upload_hashes.add(doc["document_sha256"])
    except Exception:
        pass
    excluded = set()
    if has_table(conn, "p2_excluded_papers"):
        excluded = {r[0] for r in conn.execute("SELECT paper_id FROM p2_excluded_papers")}
    found: set[str] = set()
    rows = conn.execute(
        "SELECT DISTINCT p.paper_id, p.raw_sha256, p.source_path "
        "FROM papers p JOIN evidence e ON e.paper_id = p.paper_id "
        "WHERE e.status='admitted' AND e.review_status IN ('accepted', 'accepted_with_limits')"
    ).fetchall()
    for paper_id, raw_sha, _ in rows:
        if not paper_id or paper_id in excluded:
            continue
        if raw_sha and raw_sha in upload_hashes:
            continue
        if not research_rounds.allows_paper(conn, paper_id):
            continue
        found.add(paper_id)
    return found


def _version_duplicate_found(conn, version_id: str) -> bool:
    """Check comparison receipts and completed review bundles for an explicit duplicate judgment."""
    comparisons = []
    if has_table(conn, "research_commands"):
        for cmd in conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='candidate_comparison' ORDER BY rowid DESC"
        ):
            try:
                data = json.loads(cmd["result_json"] or "{}")
                comparisons.append((data.get("packet") or {}, data.get("result") or {}, data.get("receipt") or {}))
            except (TypeError, ValueError):
                continue
    if has_table(conn, "research_candidate_comparisons"):
        for row in conn.execute(
            "SELECT packet_json, result_json, receipt_json FROM research_candidate_comparisons ORDER BY rowid DESC"
        ):
            try:
                comparisons.append((json.loads(row[0] or "{}"), json.loads(row[1] or "{}"), json.loads(row[2] or "{}")))
            except (TypeError, ValueError):
                continue
    for packet, result, receipt in comparisons:
        if version_id not in (receipt.get("candidate_version_ids") or ()):
            continue
        mapping = packet.get("candidate_mapping") or {}
        alias = next((k for k, v in mapping.items() if v == version_id), None)
        if alias and any(
            item.get("candidate_ref") == alias and item.get("novelty_status") == "duplicate"
            for item in (result.get("priority") or ())
        ):
            return True
        break
    if has_table(conn, "research_review_bundles") and has_table(conn, "research_review_attempts"):
        for row in conn.execute(
            "SELECT bundle_id FROM research_review_bundles "
            "WHERE json_extract(binding_json, '$.version_id')=? ORDER BY rowid DESC",
            (version_id,),
        ):
            for attempt in conn.execute(
                "SELECT result_json FROM research_review_attempts "
                "WHERE bundle_id=? AND role='reviewer' AND status='complete'",
                (row[0],),
            ):
                try:
                    res = json.loads(attempt[0] or "{}")
                except (TypeError, ValueError):
                    continue
                finding = (res.get("items") or {}).get(NOVELTY_CRITERION) or {}
                if finding.get("verdict") == "misaligned":
                    return True
            break
    return False


def _blocking_public_source_waits(conn) -> tuple[set[str], set[str]]:
    """Return (blocked_hit_ids, blocked_urls) from recorded public_source_http_receipt events."""
    if not has_table(conn, "events") or not has_table(conn, "jobs"):
        return set(), set()
    import time
    from ..scout.admission import _pdf_url
    from ..policy import research_rounds

    scope = research_rounds.scope_id(conn)
    jobs = {
        r[0]: {"job_id": r[0], "execution_id": r[1]}
        for r in conn.execute("SELECT job_id,execution_id FROM jobs WHERE kind='admission_download'")
    }
    latest: dict[str, dict] = {}
    attempts: dict[str, set[str]] = {}
    for ref, raw_payload in conn.execute(
        "SELECT reference,payload FROM events WHERE kind='public_source_http_receipt' ORDER BY rowid"
    ):
        try:
            value = json.loads(raw_payload or "{}")
        except (TypeError, ValueError):
            continue
        job = jobs.get(ref)
        hit_id = value.get("hit_id")
        if (
            not job
            or not hit_id
            or value.get("protocol") != "public-source-http/v1"
            or value.get("job_id") != job["job_id"]
            or value.get("execution_id") != job["execution_id"]
            or research_rounds.execution_round(conn, job["execution_id"]) != scope
        ):
            continue
        url = _pdf_url(value.get("requested_url") or "") if value.get("requested_url") else ""
        if url:
            attempts.setdefault(url, set()).add(job["job_id"])
        latest[hit_id] = value
    blocked_hits, blocked_urls = set(), set()
    now_ts = time.time()
    for hit_id, receipt in latest.items():
        if receipt.get("classification") == "downloaded":
            continue
        req_url = _pdf_url(receipt.get("requested_url") or "") if receipt.get("requested_url") else ""
        fin_url = _pdf_url(receipt.get("final_url") or "") if receipt.get("final_url") else ""
        retry_at = receipt.get("retry_at")
        retry_eligible = bool(receipt.get("retry_eligible") and not receipt.get("challenge") and type(retry_at) in {int, float})
        used = len(attempts.get(req_url, ()))
        ready = retry_eligible and now_ts >= retry_at and used < 3
        if not ready:
            blocked_hits.add(hit_id)
            if req_url:
                blocked_urls.add(req_url)
            if fin_url:
                blocked_urls.add(fin_url)
    return blocked_hits, blocked_urls


def novelty_grounding_status(
    conn,
    version: dict,
    *,
    min_supplementary_papers: int = 1,
    duplicate_found: bool | None = None,
) -> dict:
    """Read-only tri-state status of bounded counterexample novelty search and nearest-PDF admission."""
    from ..scout.admission import _pdf_url, is_open_pdf_candidate
    from ..policy import research_rounds

    mode_row = conn.execute("SELECT value FROM meta WHERE key='research_mode'").fetchone() if has_table(conn, "meta") else None
    mode = mode_row[0] if mode_row and mode_row[0] else "live"

    lineage_id = version["lineage_id"]
    searches = novelty_search_count(conn, lineage_id)
    seed_paper_ids = {
        e.get("paper_id")
        for e in (version.get("evidence") or ())
        if isinstance(e, dict) and e.get("paper_id")
    }
    supp_ids = supplementary_admitted_paper_ids(conn) - seed_paper_ids
    untried_open_pdf = 0
    if has_table(conn, "scout_hits"):
        raw_hits = [dict(r) for r in conn.execute("SELECT hit_id,url,source,status,admission_status,admitted_paper_id FROM scout_hits")]
        scoped_hits = research_rounds.filter_collection(conn, "literature_hits", raw_hits)
        blocked_hits, blocked_urls = _blocking_public_source_waits(conn)
        for hit in scoped_hits:
            if hit.get("status") == "rejected" or hit.get("admission_status") or hit.get("admitted_paper_id"):
                continue
            if not is_open_pdf_candidate(hit.get("url", ""), hit.get("source", "")):
                continue
            hit_url = _pdf_url(hit["url"]) if hit.get("url") else ""
            if hit["hit_id"] in blocked_hits or (hit_url and hit_url in blocked_urls):
                continue
            untried_open_pdf += 1

    search_blocked = False
    try:
        from ..execution.service import RuntimeService
        if has_table(conn, "execution_budget") or has_table(conn, "execution_state"):
            budget = RuntimeService(conn).budget()
            if budget.get("initialized"):
                limit = int(budget.get("limit_microusd") or 0)
                held = min(2_500_000, max(0, limit - 4_500_000))
                raw_avail = budget.get("available_microusd")
                if raw_avail is None:
                    raw_avail = budget.get("remaining_microusd")
                if max(0, max(0, int(raw_avail or 0)) - max(0, held)) <= 0:
                    search_blocked = True
    except Exception:
        pass
    if not search_blocked:
        try:
            from ..policy import research_scope
            scope = research_scope.current(conn)
            if scope is not None:
                used = research_scope.topic_query_usage(conn, research_rounds.scope_id(conn))
                if research_scope.topic_query_contract(scope, used).get("blocking_reason"):
                    search_blocked = True
        except Exception:
            pass
    if not search_blocked and has_table(conn, "jobs"):
        try:
            from ..scout.runner import search_history
            from ..policy.search_contract import availability
            if not availability(search_history(conn)).get("available", True):
                search_blocked = True
        except Exception:
            pass

    if duplicate_found is None:
        duplicate_found = _version_duplicate_found(conn, version["version_id"])
    else:
        duplicate_found = bool(duplicate_found)

    exhausted = bool(searches >= 2 or search_blocked or (mode == "fake" and searches >= 1))
    if duplicate_found:
        status: NoveltyGroundingState = "DUPLICATE_FOUND"
        satisfied = False
        novelty_verified = False
    elif searches >= 1 and len(supp_ids) >= min_supplementary_papers:
        status = "VERIFIED_NOVEL"
        satisfied = True
        novelty_verified = True
    else:
        status = "UNVERIFIED_EXHAUSTION"
        satisfied = False
        novelty_verified = False

    return {
        "protocol": GROUNDED,
        "status": status,
        "novelty_verified": novelty_verified,
        "satisfied": satisfied,
        "duplicate_found": duplicate_found,
        "novelty_searches": searches,
        "supplementary_papers": len(supp_ids),
        "supplementary_paper_ids": sorted(supp_ids),
        "untried_open_pdf_hits": untried_open_pdf,
        "search_exhausted": exhausted,
    }
