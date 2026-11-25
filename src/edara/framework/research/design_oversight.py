"""Native design oversight; facts and scientific judgments retain their owners."""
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


def is_oversight(value):
    return value in PROTOCOLS


def is_exploratory(value):
    return value in EXPLORATORY_PROTOCOLS


def is_conditional(value):
    return value in CONDITIONAL_PROTOCOLS


def protocol(conn):
    from ..policy.science import PolicyScienceService
    if not has_table(conn, "policy_science_mandates"):
        return None
    mandate = PolicyScienceService(conn).mandate() or {}
    return (mandate.get("idea_portfolio") or {}).get("oversight_protocol")


def routing_protocol(conn):
    from ..policy.science import PolicyScienceService
    mandate = PolicyScienceService(conn).mandate() or {}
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
    from ..policy.science import PolicyScienceService
    from .candidate_comparison import project_status
    status = project_status(research.conn, research, PolicyScienceService(research.conn).mandate(),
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
    excluded = {exclude_job}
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


def novelty_grounding_status(conn, version: dict, *, min_supplementary_papers: int = 2) -> dict:
    """Read-only status of bounded counterexample novelty search and nearest-PDF admission."""
    from ..scout.admission import is_open_pdf_candidate
    from ..policy import research_rounds
    from ..policy.source_reading import public_source_waits, source_wait_for
    from ..policy.search_obligations import research_mode

    lineage_id = version["lineage_id"]
    searches = novelty_search_count(conn, lineage_id)
    supp_ids = supplementary_admitted_paper_ids(conn)
    untried_open_pdf = 0
    if has_table(conn, "scout_hits"):
        raw_hits = [dict(r) for r in conn.execute("SELECT hit_id,url,source,status,admission_status,admitted_paper_id FROM scout_hits")]
        scoped_hits = research_rounds.filter_collection(conn, "literature_hits", raw_hits)
        waits = public_source_waits(conn)
        for hit in scoped_hits:
            if hit.get("status") == "rejected" or hit.get("admission_status") or hit.get("admitted_paper_id"):
                continue
            if not is_open_pdf_candidate(hit.get("url", ""), hit.get("source", "")):
                continue
            if source_wait_for(waits, hit["hit_id"], url=hit.get("url")):
                continue
            untried_open_pdf += 1

    search_blocked = False
    try:
        from ..execution.service import RuntimeService
        from ..policy.budget_stage import search_budget_blocked
        if has_table(conn, "execution_budget") or has_table(conn, "execution_state"):
            budget = RuntimeService(conn).budget()
            if budget.get("initialized") and search_budget_blocked(budget):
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

    mode = research_mode(conn)
    exhausted = bool(searches >= 2 or search_blocked or (mode == "fake" and searches >= 1))
    satisfied = bool(
        exhausted
        or (searches >= 1 and (len(supp_ids) >= min_supplementary_papers or untried_open_pdf == 0))
    )
    degraded = bool(satisfied and exhausted and (searches == 0 or len(supp_ids) < min_supplementary_papers) and mode == "live")
    return {
        "protocol": GROUNDED,
        "satisfied": satisfied,
        "degraded_after_exhaustion": degraded,
        "novelty_searches": searches,
        "supplementary_papers": len(supp_ids),
        "supplementary_paper_ids": sorted(supp_ids),
        "untried_open_pdf_hits": untried_open_pdf,
        "search_exhausted": exhausted,
    }
