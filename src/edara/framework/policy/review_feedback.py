"""Read-only, version-scoped interpretation of retained independent findings."""
from __future__ import annotations

import json

from ..execution.store import has_table, rows


def index(science):
    if not has_table(science.conn, "research_review_bundles"):
        return {}
    return _index_rows(science, rows(science.conn,
        "SELECT bundle_id,binding_json,packet_json,stage FROM research_review_bundles ORDER BY rowid"))


def current_index(science, current, problems):
    """Avoid old packets only when current per-criterion feedback is sufficient.

    A missing criterion or an unreviewed head retains its original family,
    stage and criterion history. The default Policy index remains unchanged.
    """
    if not problems or not has_table(science.conn, 'research_review_bundles'):
        return {}
    if not has_table(science.conn, 'policy_science_family_bindings'):
        return index(science)
    from ..research.reviews import evaluate_bundle, get_bundle
    history = {}
    for stored in rows(science.conn, "SELECT b.bundle_id,f.family_id,v.kind, "
            "json_extract(b.policy_json,'$.required_criteria') AS criteria FROM research_review_bundles b "
            "JOIN research_versions v ON v.version_id=json_extract(b.binding_json,'$.version_id') "
            "JOIN policy_science_family_bindings f ON f.version_id=v.version_id ORDER BY b.rowid"):
        for criterion in json.loads(stored['criteria'] or '[]'):
            history.setdefault((stored['family_id'], stored['kind'], criterion), []).append(stored['bundle_id'])
    selected = set()
    for problem in problems:
        key = (problem['family_id'], problem.get('stage'), problem.get('criterion'))
        if key not in history:
            continue
        targets = [v for v in current if v['kind'] == key[1] and science.family_for(v['version_id']) == key[0]]
        precise = []
        for target in targets:
            qualification = target.get('eligibility', {})
            identity = qualification.get('review_bundle_id')
            bundle = get_bundle(science.conn, identity) if identity and qualification.get('review_completed') else None
            if (not bundle or bundle['binding']['version_id'] != target['version_id'] or
                    problem.get('criterion') not in evaluate_bundle(science.conn, identity).get('items', {})):
                break
            precise.append(identity)
        selected.update(precise if targets and len(precise) == len(targets) else history[key])
    if not selected:
        return {}
    placeholders = ','.join('?' for _ in selected)
    return _index_rows(science, rows(science.conn,
        'SELECT bundle_id,binding_json,packet_json,stage FROM research_review_bundles '
        f'WHERE bundle_id IN ({placeholders}) ORDER BY rowid', tuple(selected)))


def _index_rows(science, records):
    from ..research.reviews import evaluate_bundle
    from ..research.policy import active_policy, blocking_finding
    policy = active_policy(science.conn)
    result = {}
    for stored in records:
        binding = json.loads(stored["binding_json"])
        version = science.research.get_version(binding["version_id"])
        family = science.family_for(binding["version_id"])
        if version is None or family is None:
            continue
        assessment = evaluate_bundle(science.conn, stored["bundle_id"])
        packet = None
        for criterion, finding in assessment.get("items", {}).items():
            key = (family, version["kind"], criterion)
            votes = finding.get("votes", [])
            if votes and packet is None:
                packet = json.loads(stored["packet_json"])
            entry = {"source_version": version["version_id"], "source_artifact": version["artifact_id"],
                "source_revision": version["revision_number"], "source_review": stored["bundle_id"],
                "passed": finding.get("passed"), "votes": votes,
                "blocking": any(blocking_finding(version["kind"], criterion, vote["verdict"], policy,
                                                 packet, finding=vote) for vote in votes)}
            result.setdefault(key, []).append(entry)
    return result


def project(problem, current, findings):
    """Unreviewed replacements neither inherit a rejection nor erase a finding."""
    relevant = [v for v in current if v["kind"] == problem.get("stage")]
    sources = findings.get((problem["family_id"], problem.get("stage"), problem.get("criterion")), [])
    if not sources:
        return problem
    views = []
    for target in relevant:
        history = [s for s in sources if s["source_artifact"] == target["artifact_id"]]
        if not history:
            continue
        source = max(history, key=lambda s: s["source_revision"])
        qualification = target.get("eligibility", {})
        current_finding = next((s for s in reversed(history) if s["source_version"] == target["version_id"]
                              and s["source_review"] == qualification.get("review_bundle_id")), None)
        if current_finding and qualification.get("review_completed"):
            source = current_finding
            applicability = "resolved" if source["passed"] else "current_blocker" if source["blocking"] else "advisory"
        else:
            applicability = "awaiting_review"
        views.append({**source, "target_version": target["version_id"], "applicability": applicability,
                      "blocking_current": applicability == "current_blocker"})
    if not views:
        return {**problem, "feedback": sources, "applicability": "historical", "blocking_current": False}
    state = ("resolved" if all(v["applicability"] == "resolved" for v in views) else
             "awaiting_review" if all(v["applicability"] in {"resolved", "awaiting_review"} for v in views) else "unresolved")
    return {**problem, "status": state, "feedback": views,
            "blocking_current": any(v["blocking_current"] for v in views),
            "applicability": "current_blocker" if any(v["blocking_current"] for v in views) else
                "awaiting_review" if state == "awaiting_review" else "resolved" if state == "resolved" else "advisory"}


def current_packet(problems):
    """New request projection only; original findings remain available by identity."""
    from copy import deepcopy
    from ..execution.store import digest
    current, history = [], []
    for source in problems:
        value = deepcopy(source)
        historical = value.get('applicability') in {'resolved', 'historical'} or value.get('status') == 'resolved'
        if historical:
            history.append({k: value[k] for k in ('problem_id', 'criterion', 'stage', 'status', 'applicability') if k in value} |
                {'detail_sha256': digest(source), 'detail_ref': {'action': 'inspect', 'target': value['problem_id']},
                 'review_refs': list(dict.fromkeys(f['source_review'] for f in value.get('feedback', []) if f.get('source_review')))})
        else:
            # A suggestion is not a mandatory unresolved core task.
            if value.get('applicability') in {'advisory', 'awaiting_review'}:
                value['required_action'] = None
            current.append(value)
    return {'feedback_projection': 'current-review-feedback/v1', 'problems': current, 'historical_feedback': history}
