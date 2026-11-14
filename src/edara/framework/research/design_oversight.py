"""Native design oversight; facts and scientific judgments retain their owners."""
from .store import has_table
from ..domain.contracts import FrameworkError

PROTOCOL = "research-design/v1"
EXPLORATORY = "research-design/v2"
CONDITIONAL = "research-design/v3"
PROTOCOLS = (PROTOCOL, EXPLORATORY, CONDITIONAL)
EXPLORATORY_PROTOCOLS = (EXPLORATORY, CONDITIONAL)
NOVELTY_CRITERION = "contribution_novelty"


def is_oversight(value):
    return value in PROTOCOLS


def is_exploratory(value):
    return value in EXPLORATORY_PROTOCOLS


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
    if oversight == CONDITIONAL:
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
