"""Native design oversight; facts and scientific judgments retain their owners."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Literal, Mapping, Sequence
import uuid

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
NOVELTY_SEARCH_EVENT_KIND = "novelty_search_recorded"
_NOVELTY_SEARCH_EVENT_KINDS = (
    NOVELTY_SEARCH_EVENT_KIND,
    "targeted_novelty_search",
    "novelty_search_completed",
)
_NOVELTY_SEARCH_JOB_KINDS = (
    "novelty_search",
    "targeted_novelty_search",
    "policy_seek_evidence",
    "seek_evidence",
)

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


def record_novelty_search(
    conn,
    *,
    lineage_id: str | None,
    job_id: str | None = None,
    branch_id: str | None = None,
    artifact_id: str | None = None,
    version_id: str | None = None,
    candidate_idea_id: str | None = None,
    query_id: str | None = None,
    queries: Sequence[str] = (),
    admitted_paper_ids: Sequence[str] = (),
    supplementary_admitted_paper_ids: Sequence[str] = (),
) -> str | None:
    """Record a targeted novelty search in immutable 32-table events without modifying legacy tables."""
    if conn is None or not lineage_id or not has_table(conn, "events"):
        return None
    norm_lineage = str(lineage_id)
    slot_id = str(job_id) if job_id else f"ns-{uuid.uuid4().hex[:16]}"
    existing = conn.execute(
        "SELECT payload FROM events WHERE kind=? AND reference=? ORDER BY rowid DESC LIMIT 1",
        (NOVELTY_SEARCH_EVENT_KIND, slot_id),
    ).fetchone()
    if existing is not None:
        try:
            prev = json.loads(existing[0] or "{}")
        except (TypeError, ValueError):
            prev = {}
        if prev.get("lineage_id") == norm_lineage:
            return slot_id
    payload = {
        "lineage_id": norm_lineage,
        "novelty_lineage_id": norm_lineage,
        "slot_id": slot_id,
        "job_id": job_id,
        "branch_id": branch_id,
        "artifact_id": artifact_id,
        "version_id": version_id,
        "candidate_idea_id": candidate_idea_id,
        "query_id": query_id,
        "queries": [str(q) for q in (queries or ())],
        "admitted_paper_ids": [str(p) for p in (admitted_paper_ids or ()) if p],
        "supplementary_admitted_paper_ids": [
            str(p) for p in (supplementary_admitted_paper_ids or ()) if p
        ],
    }
    stamp = datetime.now(timezone.utc).isoformat()
    started_tx = not conn.in_transaction
    conn.execute(
        "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
        (
            "research",
            NOVELTY_SEARCH_EVENT_KIND,
            slot_id,
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            stamp,
        ),
    )
    if started_tx:
        conn.commit()
    return slot_id


def _equivalent_lineage_ids(
    conn,
    lineage_id: str | None,
    *,
    version: Mapping[str, Any] | None = None,
) -> set[str]:
    """Reconcile br-... branch lineages with research-idea-... version lineages without merging divergent candidates."""
    ids: set[str] = set()
    if lineage_id:
        ids.add(str(lineage_id))
    version_ids: set[str] = set()
    if isinstance(version, Mapping):
        for key in ("lineage_id", "artifact_id"):
            val = version.get(key)
            if val:
                ids.add(str(val))
        vid = version.get("version_id")
        if vid:
            version_ids.add(str(vid))
    if conn is None or (not ids and not version_ids):
        return ids

    has_branches = has_table(conn, "research_tree_branches")
    has_ckpts = has_table(conn, "research_tree_checkpoints")
    has_versions = has_table(conn, "research_versions")

    for _ in range(4):
        before = (len(ids), len(version_ids))
        if has_ckpts and version_ids:
            marks = ",".join("?" for _ in version_ids)
            for (bid,) in conn.execute(
                f"SELECT DISTINCT branch_id FROM research_tree_checkpoints WHERE version_id IN ({marks})",
                tuple(sorted(version_ids)),
            ):
                if bid:
                    ids.add(str(bid))
        if has_branches and ids:
            marks = ",".join("?" for _ in ids)
            args = tuple(sorted(ids))
            for bid, blin, art_id, orig_vid, fork_reason in conn.execute(
                f"SELECT branch_id, lineage_id, artifact_id, origin_version_id, fork_reason "
                f"FROM research_tree_branches "
                f"WHERE branch_id IN ({marks}) OR lineage_id IN ({marks}) OR artifact_id IN ({marks})",
                args * 3,
            ):
                if bid:
                    ids.add(str(bid))
                if blin:
                    ids.add(str(blin))
                if art_id:
                    ids.add(str(art_id))
                if orig_vid and fork_reason != "divergent_candidate":
                    version_ids.add(str(orig_vid))
        if has_ckpts and has_branches and ids:
            marks = ",".join("?" for _ in ids)
            args = tuple(sorted(ids))
            for (vid,) in conn.execute(
                f"SELECT DISTINCT c.version_id FROM research_tree_checkpoints c "
                f"JOIN research_tree_branches b ON b.branch_id = c.branch_id "
                f"WHERE c.version_id IS NOT NULL AND (b.branch_id IN ({marks}) OR b.lineage_id IN ({marks}) OR b.artifact_id IN ({marks}))",
                args * 3,
            ):
                if vid:
                    version_ids.add(str(vid))
        if has_versions and (ids or version_ids):
            clauses: list[str] = []
            v_args: list[str] = []
            if ids:
                marks = ",".join("?" for _ in ids)
                s_ids = sorted(ids)
                clauses.append(f"lineage_id IN ({marks}) OR artifact_id IN ({marks})")
                v_args.extend(s_ids)
                v_args.extend(s_ids)
            if version_ids:
                v_marks = ",".join("?" for _ in version_ids)
                clauses.append(f"version_id IN ({v_marks})")
                v_args.extend(sorted(version_ids))
            for vid, vlin, vart in conn.execute(
                f"SELECT version_id, lineage_id, artifact_id FROM research_versions WHERE {' OR '.join(clauses)}",
                tuple(v_args),
            ):
                if vid:
                    version_ids.add(str(vid))
                if vlin:
                    ids.add(str(vlin))
                if vart:
                    ids.add(str(vart))
        if (len(ids), len(version_ids)) == before:
            break
    return ids


def _count_novelty_searches(conn, lineage_ids: set[str], exclude_job=None) -> int:
    if conn is None or not lineage_ids:
        return 0
    excluded = {exclude_job} if exclude_job else set()
    current = exclude_job
    while current and has_table(conn, "jobs"):
        parent = conn.execute("SELECT parent_job_id FROM jobs WHERE job_id=?", (current,)).fetchone()
        current = parent[0] if parent else None
        if not current or current in excluded:
            break
        excluded.add(current)

    slots: set[str] = set()
    if has_table(conn, "policy_steps"):
        for row in conn.execute("SELECT action_job_id,decision_json,step_id FROM policy_steps WHERE action='seek_evidence'"):
            if row[0] in excluded:
                continue
            try:
                decision = json.loads(row[1] or "{}")
            except (TypeError, ValueError):
                continue
            if (decision.get("parameters") or {}).get("novelty_lineage_id") in lineage_ids:
                slots.add(str(row[0] or row[2]))

    if has_table(conn, "events"):
        marks = ",".join("?" for _ in _NOVELTY_SEARCH_EVENT_KINDS)
        for ev_id, ref, raw_payload in conn.execute(
            f"SELECT event_id, reference, payload FROM events WHERE kind IN ({marks})",
            _NOVELTY_SEARCH_EVENT_KINDS,
        ):
            try:
                payload = json.loads(raw_payload or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            ev_lineage = payload.get("lineage_id") or payload.get("novelty_lineage_id")
            if ev_lineage not in lineage_ids:
                continue
            if payload.get("job_id") in excluded or ref in excluded:
                continue
            slot = payload.get("slot_id") or payload.get("job_id") or ref or str(ev_id)
            if slot in excluded:
                continue
            slots.add(str(slot))

    if has_table(conn, "jobs"):
        marks = ",".join("?" for _ in _NOVELTY_SEARCH_JOB_KINDS)
        for job_id, raw_payload, status in conn.execute(
            f"SELECT job_id, payload, status FROM jobs WHERE kind IN ({marks})",
            _NOVELTY_SEARCH_JOB_KINDS,
        ):
            if job_id in excluded or status in {"failed", "cancelled"}:
                continue
            try:
                payload = json.loads(raw_payload or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            params = payload.get("parameters") if isinstance(payload.get("parameters"), dict) else {}
            job_lineage = (
                payload.get("lineage_id")
                or payload.get("novelty_lineage_id")
                or params.get("novelty_lineage_id")
                or params.get("lineage_id")
            )
            if job_lineage in lineage_ids:
                slots.add(str(job_id))
    return len(slots)


def novelty_search_count(conn, lineage_id, exclude_job=None):
    """Count original allocated searches across versions; attempts share their slot."""
    if not lineage_id:
        return 0
    lineage_ids = _equivalent_lineage_ids(conn, str(lineage_id))
    return _count_novelty_searches(conn, lineage_ids, exclude_job=exclude_job)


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

    lineage_id = str(version.get("lineage_id") or version.get("artifact_id") or "")
    eq_ids = _equivalent_lineage_ids(conn, lineage_id or None, version=version)
    searches = _count_novelty_searches(conn, eq_ids)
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
        vid = version.get("version_id")
        duplicate_found = _version_duplicate_found(conn, vid) if vid else False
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
