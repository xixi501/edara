"""Pure scoped contracts for Topic reading, core selection and exploration.

Adapted from archived reading_selection and AtomFocusPortfolio coverage/binding,
assertion_content_key hints, and P2 Canonicalizer's explicit equivalence claims.
Scientific equivalence remains an independent Review judgment.
"""
from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace
from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..domain.review_packet import project
from ..execution.store import digest

PROTOCOL = "topic-core-contracts/v1"
KINDS = ("paper_selection", "core_draft", "core_review", "core_exploration", "core_sources_draft", "core_sources_review")
SOURCE_POLICY = {"protocol": "topic-core-sources/v1", "max_sources": 12}
SOURCE_CRITERIA = ("topic_relevance", "technical_coverage", "redundancy", "selection_bound")
CRITERIA = ("source_semantics", "unit_conditions", "relevance", "deduplication", "coverage")


class PaperChoice(Contract):
    candidate_id: str = Field(min_length=1)
    verdict: Literal["accepted", "supporting", "rejected", "deferred"]
    reason: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()


class TopicPaperSelection(Contract):
    items: tuple[PaperChoice, ...]


class CoreChoice(Contract):
    atom_id: str = Field(min_length=1)
    role: Literal["core", "supporting", "context", "excluded"]
    reason: str = Field(min_length=1)
    rq_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class SemanticMerge(Contract):
    representative_atom_id: str = Field(min_length=1)
    member_ids: tuple[str, ...] = Field(min_length=2)
    equivalence_reason: str = Field(min_length=1)
    conditions_by_member: dict[str, list[str]]
    condition_equivalence_reason: str = Field(min_length=1)


class CoverageGap(Contract):
    rq_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class PortfolioGap(Contract):
    dimension: Literal["core_count"]
    target_min: int = Field(ge=1)
    reason: str = Field(min_length=1)


class CoreSourceChoice(Contract):
    candidate_id: str = Field(min_length=1)
    role: Literal["core", "auxiliary", "reserve"]
    reason: str = Field(min_length=1)
    rq_ids: tuple[str, ...] = ()
    technical_approach: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()


class CoreSourcesDraft(Contract):
    items: tuple[CoreSourceChoice, ...]
    coverage_gaps: tuple[CoverageGap, ...] = ()


class CoreSourceFinding(Contract):
    criterion: Literal["topic_relevance", "technical_coverage", "redundancy", "selection_bound"]
    candidate_ids: tuple[str, ...]
    verdict: Literal["accepted", "needs_revision"]
    reason: str = Field(min_length=1)


class CoreSourcesReview(Contract):
    verdict: Literal["accepted", "needs_revision"]
    findings: tuple[CoreSourceFinding, ...] = Field(min_length=1)


class CoreSetDraft(Contract):
    items: tuple[CoreChoice, ...]
    merges: tuple[SemanticMerge, ...] = ()
    coverage_gaps: tuple[CoverageGap, ...] = ()
    portfolio_gaps: tuple[PortfolioGap, ...] = Field(
        default=(), exclude_if=lambda value: not value)


class CoreFinding(Contract):
    criterion: Literal["source_semantics", "unit_conditions", "relevance", "deduplication", "coverage"]
    atom_ids: tuple[str, ...]
    verdict: Literal["accepted", "needs_revision"]
    reason: str = Field(min_length=1)
    source_refs: tuple[str, ...] = ()


class CoreSetReview(Contract):
    verdict: Literal["accepted", "needs_revision"]
    findings: tuple[CoreFinding, ...] = Field(min_length=1)


class ExplorationGap(Contract):
    explored_scope: str = Field(min_length=1)
    exploration_basis: str = Field(min_length=1)
    unresolved_question: str = Field(min_length=1)
    not_established: tuple[str, ...] = Field(min_length=1)


class RelationCoverage(Contract):
    relation: Literal["support", "counterexample", "boundary", "extension"]
    status: Literal["found", "not_observed", "not_applicable", "insufficient"]
    evidence_refs: tuple[str, ...] = ()
    reason: str = Field(min_length=1)


class CoreExplorationAssessment(Contract):
    atom_id: str = Field(min_length=1)
    verdict: Literal["sufficient", "gap", "needs_more", "technical_wait"]
    query_refs: tuple[str, ...] = ()
    read_refs: tuple[str, ...] = ()
    fact_refs: tuple[str, ...] = ()
    review_refs: tuple[str, ...] = ()
    reason: str = Field(min_length=1)
    developments: tuple[str, ...] = ()
    applicability: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    gap: ExplorationGap | None = None
    next_searches: tuple[str, ...] = ()
    relation_coverage: tuple[RelationCoverage, ...] = Field(
        default=(), exclude_if=lambda value: not value)


MODELS = dict(zip(KINDS, (TopicPaperSelection, CoreSetDraft, CoreSetReview, CoreExplorationAssessment, CoreSourcesDraft, CoreSourcesReview)))


def _fail(message):
    raise FrameworkError("topic_core_contract_invalid", message)


def _source_policy(value):
    if (not isinstance(value, dict) or set(value) != {"protocol", "max_sources"}
            or value.get("protocol") != SOURCE_POLICY["protocol"]
            or type(value.get("max_sources")) is not int or not 1 <= value["max_sources"] <= 12):
        _fail("Source selection requires an explicitly frozen paper limit between one and twelve")
    return value


def _plain(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else deepcopy(value)


def _pick(value, fields):
    return {key: deepcopy(value[key]) for key in fields if key in value}


def _unique(values, label):
    if any(not isinstance(v, str) or not v.strip() for v in values) or len(values) != len(set(values)):
        _fail(label + " must contain distinct nonempty identities")
    return set(values)


def _subset(values, allowed, label):
    if not _unique(values, label) <= set(allowed):
        _fail(label + " escapes the frozen packet")


def _topic(value):
    value = _plain(value)
    brief = value.get("brief", {})
    if brief:
        questions = list(zip(value["rq_ids"], brief["research_questions"]))
        topic = brief["topic"]
    else:
        questions = [(q["rq_id"], q.get("question", q.get("text", ""))) for q in value["questions"]]
        topic = value["topic"]
    ids = [q[0] for q in questions]
    _unique(ids, "Topic questions")
    scope = tuple(value.get("scope_rq_ids") or ids)
    _subset(scope, ids, "Topic scope")
    if not scope:
        _fail("Topic scope is empty")
    primary = tuple(value.get("required_rq_ids") or value.get("primary_rq_ids") or scope[:1])
    _subset(primary, scope, "Primary questions")
    return SimpleNamespace(rq_ids=tuple(ids), scope_rq_ids=scope, primary_rq_ids=primary,
                           brief=SimpleNamespace(topic=topic, research_questions=[q[1] for q in questions]))


def assertion_content_key(atom):
    """Source-independent grouping hint, never a scientific equivalence decision."""
    def normalized(value):
        if isinstance(value, str):
            return " ".join(value.split()).casefold()
        if isinstance(value, (list, tuple)):
            return [normalized(item) for item in value]
        if isinstance(value, dict):
            return {key: normalized(child) for key, child in value.items()}
        return value
    return "assertion-content-v2-" + digest(normalized({
        key: atom.get(key, []) for key in ("mechanism", "conditions", "expected_effect", "measurement")}))


def _candidate(value):
    result = _pick(value, ("source", "title", "abstract", "url", "doi", "year", "source_identity",
                           "external_id", "metadata_receipt_refs", "limitations", "retrieval_scope"))
    result["candidate_id"] = value.get("candidate_id", value.get("hit_id"))
    return result


def _atom(value):
    result = _pick(value, ("content_hash", "paper_id", "raw_sha256", "section_id", "text_sha256",
                           "claim", "quote", "quote_start", "quote_end", "extraction_scope"))
    result["atom_id"] = value.get("atom_id", value.get("evidence_id"))
    payload = value.get("payload", {})
    if isinstance(payload, str):
        payload = json.loads(payload)
    for key, alternatives in {"mechanism": ("mechanism", "mechanisms"),
                              "conditions": ("conditions", "condition"),
                              "measurement": ("measurement", "measurements", "metrics", "metric"),
                              "expected_effect": ("expected_effect", "effect"),
                              "limitations": ("limitations",)}.items():
        selected = next((value[name] for name in alternatives if name in value), None)
        if selected is None:
            selected = next((payload[name] for name in alternatives if name in payload), [])
        result[key] = [selected] if isinstance(selected, str) and key == "conditions" else deepcopy(selected)
    result["assertion_content_key"] = assertion_content_key(result)
    return result


def _source(value):
    result = _pick(value, ("source_ref", "paper_id", "raw_sha256", "title", "year", "doi", "url",
                           "parse_sha256", "read_scope", "limitations", "selection_candidate_ids"))
    result["sections"] = [_pick(s, ("section_id", "title", "text", "text_sha256", "page"))
                          for s in value.get("sections", [])]
    result["source_fidelity"] = [
        {**_pick(review, ("review_id", "reviewer", "verdict")),
         "findings": [_pick(f, ("code", "message")) for f in review.get("findings", [])]}
        for review in value.get("source_fidelity", [])]
    return result


def _exploration(value, target_hash):
    result = _pick(value, ("pending", "unknown", "technical_failures", "stop_reason", "limitations"))
    fields = ("query", "status", "hit_ids", "source_ref", "paper_id", "raw_sha256", "section_ids",
              "evidence_id", "quote", "conditions", "limitations", "actual_relation", "review_id",
              "review_verdict", "verdict", "reviewer", "target_kind", "edge_id", "artifact_sha256",
              "reason", "response_hash", "content_hash", "target_sha256",
              "independence", "job_id", "source_key")
    for plural, ref, fallback in (("queries", "query_ref", "job_id"), ("reads", "read_ref", "job_id"),
                                  ("facts", "fact_ref", "evidence_id"), ("reviews", "review_ref", "review_id"),
                                  ("assessments", "assessment_ref", "evidence_id")):
        result[plural] = []
        for item in value.get(plural, []):
            if item.get("target_sha256") != target_hash:
                _fail("Exploration receipt targets another frozen atom")
            record = _pick(item, fields)
            record[ref] = item.get(ref, item.get(fallback))
            result[plural].append(record)
        _unique([item[ref] for item in result[plural]], plural)
    if "reuse_manifest" in value:
        manifest = value["reuse_manifest"]
        if manifest.get("target_sha256") != target_hash:
            _fail("Evidence reuse provenance belongs to a different target")
        needs = []
        for need in manifest.get("needs", []):
            projected = _pick(need, ("need_id", "original_target_sha256", "cumulative_rounds",
                "cumulative_queries", "cumulative_reads", "costs", "stop_reason"))
            projected["rounds"] = [_pick(turn, ("job_id", "need_id", "ordinal", "status", "execution_id",
                "source_round_id", "request_sha256", "result_sha256", "original_target_sha256", "query_count"))
                for turn in need.get("rounds", [])]
            needs.append(projected)
        result["reuse_manifest"] = {"target_sha256": target_hash, "needs": needs}
    result["candidate_dispositions"] = []
    for item in value.get("candidate_dispositions", []):
        if item.get("target_sha256") != target_hash or type(item.get("relevant")) is not bool:
            _fail("Candidate disposition has another target or no explicit relevance verdict")
        result["candidate_dispositions"].append(_pick(item, (
            "disposition_ref", "hit_id", "canonical_hit_id", "source_key", "query_refs", "relevant",
            "reason", "limitations", "screen_job_id", "screen_result_sha256", "target_sha256")))
    _unique([item["disposition_ref"] for item in result["candidate_dispositions"]], "Candidate dispositions")
    result['deferred_candidates'] = []
    for item in value.get('deferred_candidates', []):
        if item.get('target_sha256') != target_hash or item.get('status') != 'not_screened' or 'relevant' in item:
            _fail('Deferred candidates cannot carry an invented scientific disposition')
        result['deferred_candidates'].append(_pick(item, (
            'hit_id', 'source_key', 'query_refs', 'status', 'screen_job_id', 'target_sha256', 'reason')))
    return result


def build_packet(*, kind, topic, round_id, candidates=(), atoms=(), sources=(),
                 core_set=None, target=None, exploration=None, paper_selection=None, revision_context=None,
                 source_selection_policy=None, core_sources=None, source_revision_context=None,
                 source_equivalences=(), core_portfolio=None, source_recovery=None, core_recovery=None):
    if kind not in KINDS or not isinstance(round_id, str) or not round_id.strip():
        _fail("A known task kind and explicit round identity are required")
    contract = _topic(topic)
    artifact = {"candidates": [_candidate(_plain(v)) for v in candidates],
                "atoms": [_atom(_plain(v)) for v in atoms],
                "sources": [_source(_plain(v)) for v in sources]}
    if core_portfolio is not None:
        artifact["core_portfolio"] = deepcopy(core_portfolio)
    if core_recovery is not None:
        if kind not in {'core_draft', 'core_review'} or core_recovery.get('round_id') != round_id:
            _fail('Portfolio recovery must belong to its same-round proposal and independent review')
        artifact['core_recovery'] = deepcopy(core_recovery)
    if core_sources is None:
        for source in artifact["sources"]:
            source.pop("selection_candidate_ids", None)
    _unique([v["candidate_id"] for v in artifact["candidates"]], "Candidates")
    _unique([v["atom_id"] for v in artifact["atoms"]], "Atoms")
    if paper_selection is not None:
        if kind not in {"core_draft", "core_review", "core_sources_draft", "core_sources_review"}:
            _fail("Paper selection context is only for core formation and its independent Review")
        saved_selection = _plain(paper_selection)
        previous = saved_selection["packet"]
        selected = validate_selection(saved_selection["result"], previous)
        if previous["round_id"] != round_id or previous["review_packet"]["allowed_rq_ids"] != list(contract.scope_rq_ids):
            _fail("Paper selection belongs to another round or question scope")
        frozen_candidates = [_candidate(candidate) for candidate in previous["review_packet"]["artifact"]["candidates"]]
        if artifact["candidates"] and artifact["candidates"] != frozen_candidates:
            _fail("Core paper candidates differ from their frozen selection")
        artifact["candidates"] = frozen_candidates
        artifact["paper_selection"] = {"packet_id": previous["packet_id"],
            "packet_sha256": previous["packet_sha256"], **selected.model_dump(mode="json")}
    if source_selection_policy is not None:
        artifact["source_selection_policy"] = deepcopy(_source_policy(source_selection_policy))
    if kind in {"core_sources_draft", "core_sources_review"} and (paper_selection is None or source_selection_policy is None):
        _fail("Core source selection needs frozen candidate dispositions and an explicit policy")
    if source_recovery is not None:
        if kind != 'core_sources_draft' or source_recovery.get('protocol') != 'core-source-recovery/v1':
            _fail('Source recovery belongs to a new source proposal')
        known = {item['candidate_id'] for item in artifact['candidates']}
        blocked = source_recovery.get('blocked_sources',[])
        _subset([item['candidate_id'] for item in blocked],known,'Unavailable source candidates')
        previous = source_recovery.get('previous_core_candidate_ids',[])
        _subset(previous,known,'Previous core source candidates')
        if (not set(previous) & {item['candidate_id'] for item in blocked}
                or not source_recovery.get('previous_draft_id') or not source_recovery.get('previous_review_id')
                or any(item.get('status') not in {'access_blocked','retry_exhausted'} for item in blocked)):
            _fail('Source recovery requires a prior reviewed selection and unavailable selected sources')
        artifact['source_recovery'] = {key:deepcopy(source_recovery[key]) for key in
            ('protocol','previous_draft_id','previous_review_id','previous_core_candidate_ids')}
        artifact['source_recovery']['blocked_sources'] = [
            _pick(item,('candidate_id','status','requested_url','download_job_id','receipt_sha256')) for item in blocked]
    if source_equivalences:
        if kind != "core_sources_draft":
            _fail("Source equivalence facts belong to their frozen selection draft")
        known = {item["candidate_id"] for item in artifact["candidates"]}
        groups = []
        seen = set()
        for group in source_equivalences:
            members = list(group["candidate_ids"])
            _subset(members, known, "Equivalent source candidates")
            if len(members)<2 or seen & set(members):
                _fail("Equivalent source groups must be distinct and nontrivial")
            seen.update(members)
            groups.append({"candidate_ids":members,"basis":"same_source_identity_or_bound_raw_bytes"})
        artifact["source_equivalences"] = groups
    if source_selection_policy is not None and kind in {"core_draft", "core_review"} and core_sources is None:
        _fail("The bounded source policy requires independently reviewed source membership")
    if core_sources is not None:
        saved_sources = _plain(core_sources)
        source_packet = saved_sources["packet"]
        source_draft = validate_core_sources(saved_sources["result"], source_packet)
        if (source_packet["round_id"] != round_id
                or source_packet["review_packet"]["artifact"].get("source_selection_policy") != source_selection_policy
                or source_packet["review_packet"]["allowed_rq_ids"] != list(contract.scope_rq_ids)
                or source_packet["review_packet"]["artifact"]["paper_selection"] != artifact.get("paper_selection")):
            _fail("Core source choice belongs to another round, scope or candidate selection")
        if kind == "core_sources_review" and source_packet["review_packet"]["artifact"].get("source_equivalences"):
            artifact["source_equivalences"] = deepcopy(source_packet["review_packet"]["artifact"]["source_equivalences"])
        if kind == 'core_sources_review' and source_packet['review_packet']['artifact'].get('source_recovery'):
            artifact['source_recovery'] = deepcopy(source_packet['review_packet']['artifact']['source_recovery'])
        artifact["core_sources"] = {"record_id": saved_sources["record_id"],
            "packet_sha256": source_packet["packet_sha256"], **source_draft.model_dump(mode="json")}
        if kind in {"core_draft", "core_review"}:
            source_review = saved_sources.get("review")
            if not source_review or source_review.get("target_id") != saved_sources["record_id"]:
                _fail("Core formation requires the exact independent source-selection Review")
            reviewed = validate_core_sources_review(source_review["result"], source_review["packet"])
            review_material = source_review["packet"]["review_packet"]["artifact"]
            if (reviewed.verdict != "accepted" or review_material.get("core_sources") != artifact["core_sources"]
                    or source_review["packet"]["round_id"] != round_id
                    or review_material.get("paper_selection") != artifact.get("paper_selection")
                    or source_review["packet"]["review_packet"]["allowed_rq_ids"] != list(contract.scope_rq_ids)):
                _fail("Unapproved sources cannot form the Topic core")
            artifact["core_sources"]["review_id"] = source_review["record_id"]
            artifact["core_sources"]["review_packet_sha256"] = source_review["packet"]["packet_sha256"]
            selected_ids = {item.candidate_id for item in source_draft.items if item.role == "core"}
            if any(not set(source.get("selection_candidate_ids", [])) & selected_ids for source in artifact["sources"]):
                _fail("Core source material escapes the independently selected papers")
            papers = {source.get("paper_id") for source in artifact["sources"]}
            if any(atom.get("paper_id") not in papers for atom in artifact["atoms"]):
                _fail("An atom from an unselected paper cannot enter Core formation")
    if kind == "core_sources_review" and core_sources is None:
        _fail("Source Review requires its exact frozen proposal")
    if source_revision_context is not None:
        if kind != "core_sources_draft":
            _fail("Source revision feedback is only for the selection author")
        prior = _plain(source_revision_context)
        previous = validate_core_sources(prior["result"], prior["packet"])
        review = prior["review"]
        reviewed = validate_core_sources_review(review["result"], review["packet"])
        if (prior["packet"]["round_id"] != round_id or reviewed.verdict != "needs_revision"
                or review.get("target_id") != prior["record_id"]
                or prior["packet"]["review_packet"]["artifact"]["paper_selection"] != artifact.get("paper_selection")):
            _fail("Source revision requires the unchanged same-round candidate set and original rejection")
        artifact["source_revision_context"] = {"previous_draft_id": prior["record_id"],
            "previous_draft": previous.model_dump(mode="json"), "review": reviewed.model_dump(mode="json")}
    if revision_context is not None:
        if kind != "core_draft":
            _fail("Previous Core Review feedback belongs only to its revision author")
        context = _plain(revision_context)
        if context.get("round_id") != round_id or not context.get("previous_core_set_id"):
            _fail("Core revision needs its exact same-round predecessor")
        previous_packet = build_packet(kind="core_draft", topic=topic, round_id=round_id,
            candidates=candidates, atoms=atoms, sources=sources, paper_selection=paper_selection, core_sources=core_sources,
            source_selection_policy=source_selection_policy, core_portfolio=core_portfolio)
        previous_draft = validate_core_set(context["previous_draft"], previous_packet).model_dump(mode="json")
        review_packet = build_packet(kind="core_review", topic=topic, round_id=round_id,
            candidates=candidates, atoms=atoms, sources=sources, paper_selection=paper_selection,
            core_set={"core_set_id": context["previous_core_set_id"], "draft": previous_draft},
            core_sources=core_sources, source_selection_policy=source_selection_policy,
            core_portfolio=core_portfolio)
        previous_review = validate_core_review(context["review"], review_packet)
        if previous_review.verdict != "needs_revision":
            _fail("An accepted frozen core set cannot be revised by resampling")
        artifact["revision_context"] = {"round_id": round_id,
            "previous_core_set_id": context["previous_core_set_id"], "previous_draft": previous_draft,
            "review": previous_review.model_dump(mode="json")}
    core_id = core_hash = target_hash = None
    if core_set is not None:
        saved = _plain(core_set)
        draft = CoreSetDraft.model_validate(saved.get("draft", saved)).model_dump(mode="json")
        for item in draft["items"]:
            _subset(item["rq_ids"], contract.scope_rq_ids, "Frozen core RQ references")
        _subset({g["rq_id"] for g in draft["coverage_gaps"]}, contract.scope_rq_ids, "Frozen coverage gaps")
        core_hash = digest(draft)
        core_id = saved.get("core_set_id", "core-set-" + digest([round_id, draft])[:24])
        candidate_ids = {a["atom_id"] for a in artifact["atoms"]}
        draft_ids = {item["atom_id"] for item in draft["items"]}
        if (kind == "core_review" and candidate_ids != draft_ids
                or kind == "core_exploration" and not candidate_ids <= draft_ids):
            _fail("Frozen core set and candidate material have incompatible atom coverage")
        artifact["core_set"] = draft
    if target is not None:
        target = _pick(_plain(target), ("atom_id", "atom_sha256", "proposition", "mechanism",
                                        "conditions", "measurement", "need_id", "requested_need",
                                        "search_scope", "limits"))
        if not target.get("atom_id") or not target.get("atom_sha256"):
            _fail("Exploration target must bind the exact atom and content hash")
        bound_atom = next((a for a in artifact["atoms"] if a["atom_id"] == target["atom_id"]), None)
        if not bound_atom or bound_atom.get("content_hash") != target["atom_sha256"]:
            _fail("Exploration target content differs from its frozen core candidate")
        target_hash = digest(target)
        artifact["target"] = target
        artifact["exploration"] = _exploration(_plain(exploration or {}), target_hash)
    if kind == 'core_review' and core_set is not None:
        artifact['review_checklist'] = core_review_checklist(artifact)
    if kind in {"core_review", "core_exploration"} and core_set is None:
        _fail("This task needs a frozen core set")
    if kind == "core_exploration" and target is None:
        _fail("Exploration assessment needs its exact target")
    if kind == "core_exploration":
        full = artifact["core_set"]
        selected = next((item for item in full["items"] if item["atom_id"] == target["atom_id"]), None)
        if not selected or selected["role"] != "core" or not selected["rq_ids"]:
            _fail("Exploration requires an actual core and its scoped research questions")
        merges = [group for group in full["merges"] if group["representative_atom_id"] == target["atom_id"]]
        member_ids = {target["atom_id"], *(identity for group in merges for identity in group["member_ids"])}
        artifact["core_set"] = {"items": [item for item in full["items"] if item["atom_id"] in member_ids],
                                "merges": merges, "coverage_gaps": []}
        artifact["atoms"] = [atom for atom in artifact["atoms"] if atom["atom_id"] in member_ids]
        source_ids = {atom.get("paper_id") for atom in artifact["atoms"]}
        source_ids.update(item.get("paper_id") for group in ("reads", "facts", "assessments")
                          for item in artifact["exploration"].get(group, []))
        artifact["sources"] = [source for source in artifact["sources"] if source.get("paper_id") in source_ids]
        artifact["candidates"] = []
        scoped = tuple(identity for identity in contract.scope_rq_ids if identity in selected["rq_ids"])
        contract = SimpleNamespace(rq_ids=contract.rq_ids, scope_rq_ids=scoped,
                                   primary_rq_ids=tuple(q for q in contract.primary_rq_ids if q in scoped) or scoped[:1],
                                   brief=contract.brief)
        if core_portfolio is not None:
            artifact["exploration_contract"] = "core-exploration/v2"
    packet = project(contract, artifact, kind=kind,
                     rubric=tuple({"criterion": item} for item in (CRITERIA if kind == "core_review" else SOURCE_CRITERIA))
                     if kind in {"core_review", "core_sources_review"} else ())
    body = {"protocol": PROTOCOL, "kind": kind, "round_id": round_id, "core_set_id": core_id,
            "core_set_sha256": core_hash, "target_sha256": target_hash,
            "review_packet": packet.model_dump(mode="json")}
    if kind in {"core_sources_draft", "core_sources_review"}:
        body["core_sources_id"] = artifact.get("core_sources", {}).get("record_id")
    sha = digest(body)
    return {**body, "packet_id": "topic-core-packet-" + sha[:24], "packet_sha256": sha}


def binding(packet):
    body = {k: v for k, v in packet.items() if k not in {"packet_id", "packet_sha256"}}
    sha = digest(body)
    if (packet.get("protocol") != PROTOCOL or packet.get("packet_sha256") != sha
            or packet.get("packet_id") != "topic-core-packet-" + sha[:24]):
        _fail("Packet identity differs from its frozen scope")
    return {key: packet[key] for key in ("packet_id", "packet_sha256", "round_id",
                                        "core_set_id", "core_set_sha256", "target_sha256")}


def _material(packet, kind):
    binding(packet)
    if packet["kind"] != kind:
        _fail("Output belongs to a different task")
    return packet["review_packet"]["artifact"]


def _source_refs(material):
    refs = set()
    for source in material["sources"]:
        refs.update(source[key] for key in ("source_ref", "paper_id") if source.get(key))
        refs.update(s["section_id"] for s in source["sections"] if s.get("section_id"))
    return refs


def validate_selection(raw, packet):
    material = _material(packet, "paper_selection")
    result = TopicPaperSelection.model_validate(raw)
    known = {v["candidate_id"] for v in material["candidates"]}
    if _unique([v.candidate_id for v in result.items], "Selection") != known:
        _fail("Selection must cover every frozen candidate exactly once")
    return result


def validate_core_sources(raw, packet):
    material = _material(packet, "core_sources_draft")
    return _validate_core_source_choices(raw, material, packet["review_packet"]["allowed_rq_ids"])


def _validate_core_source_choices(raw, material, allowed_rq_ids):
    policy = _source_policy(material.get("source_selection_policy"))
    result = CoreSourcesDraft.model_validate(raw)
    known = {v["candidate_id"]: v for v in material["candidates"]}
    if not _unique([v.candidate_id for v in result.items], "Source choices") <= set(known):
        _fail("Source choices must reference distinct frozen candidates")
    selected = [item for item in result.items if item.role == "core"]
    if not 1 <= len(selected) <= policy["max_sources"]:
        _fail("Select nonempty core source papers within the frozen limit, including any selected seed")
    source_ids = [known[item.candidate_id].get("source_identity", item.candidate_id) for item in selected]
    _unique([digest(value) if isinstance(value, dict) else value for value in source_ids],
            "Selected source identities")
    chosen = {item.candidate_id for item in selected}
    unavailable = {item['candidate_id'] for item in material.get('source_recovery',{}).get('blocked_sources',[])}
    if chosen & unavailable:
        _fail('Unavailable sources cannot remain core in the recovery proposal; choose alternatives or disclose reduced coverage')
    if any(len(chosen & set(group["candidate_ids"]))>1 for group in material.get("source_equivalences", [])):
        _fail("The same paper cannot take multiple core source slots through different candidate identities")
    allowed = set(allowed_rq_ids)
    covered = set()
    for item in result.items:
        _subset(item.rq_ids, allowed, "Source question coverage")
        if item.role == "core":
            if not item.rq_ids:
                _fail("Every selected source needs explicit Topic question coverage")
            covered.update(item.rq_ids)
    # Question IDs group findings; several distinct gaps can concern one RQ.
    # Keep every reason in the draft and review packet, using sets only for coverage.
    gaps = _unique({gap.rq_id for gap in result.coverage_gaps}, "Source coverage gaps")
    if gaps | covered != allowed:
        _fail("Source choice must cover or explicitly disclose every scoped question")
    return result


def validate_core_sources_review(raw, packet):
    material = _material(packet, "core_sources_review")
    proposal = material["core_sources"]
    draft = _validate_core_source_choices({k: proposal[k] for k in ("items", "coverage_gaps")},
        material, packet["review_packet"]["allowed_rq_ids"])
    result = CoreSourcesReview.model_validate(raw)
    known = {item["candidate_id"] for item in material["candidates"]}
    selected = {item.candidate_id for item in draft.items if item.role=="core"}
    checked = {criterion: set() for criterion in SOURCE_CRITERIA}
    for finding in result.findings:
        _subset(finding.candidate_ids, known, "Source Review candidates")
        checked[finding.criterion].update(finding.candidate_ids)
    negative = any(f.verdict == "needs_revision" for f in result.findings)
    if result.verdict == "needs_revision" and negative:
        return result  # As with Core Review, a valid rejection requires revision, never acceptance.
    if any(not selected <= ids for ids in checked.values()):
        _fail("Independent source Review must assess every selected core source against every criterion")
    if (result.verdict == "accepted") == negative:
        _fail("Source Review verdict differs from its findings")
    return result


def validate_core_set(raw, packet):
    material = _material(packet, "core_draft")
    result = CoreSetDraft.model_validate(raw)
    atoms = {v["atom_id"]: v for v in material["atoms"]}
    roles = {v.atom_id: v.role for v in result.items}
    if _unique([v.atom_id for v in result.items], "Core decisions") != set(atoms):
        _fail("Core decisions must cover every frozen atom exactly once")
    core = {v.atom_id for v in result.items if v.role == "core"}
    if not core:
        _fail("The independent core set must be nonempty")
    from .core_revision import validate_change
    validate_change(result.model_dump(mode='json'), material.get('core_recovery'))
    portfolio = material.get("core_portfolio")
    if portfolio is not None:
        if len(core) > portfolio["max_core_atoms"]:
            _fail("The focused core portfolio exceeds its hard atom ceiling")
        gaps = [item for item in result.portfolio_gaps if item.dimension == "core_count"]
        if len(core) < portfolio["target_min_core_atoms"]:
            if len(gaps) != 1 or gaps[0].target_min != portfolio["target_min_core_atoms"]:
                _fail("A core portfolio below its target floor needs one explicit core_count gap")
        elif result.portfolio_gaps:
            _fail("A core portfolio at or above its target floor cannot claim a core_count gap")
    allowed = set(packet["review_packet"]["allowed_rq_ids"])
    covered = set()
    for item in result.items:
        _subset(item.rq_ids, allowed, "Core RQ references")
        if item.role == "core":
            if not item.rq_ids:
                _fail("Every core needs an explicit RQ justification")
            covered.update(item.rq_ids)
    gaps = _unique({v.rq_id for v in result.coverage_gaps}, "Coverage gaps")
    if gaps | covered != allowed:
        _fail("Every in-scope RQ must be covered or explicitly unresolved")
    merged = set()
    for group in result.merges:
        members = _unique(group.member_ids, "Merge members")
        if not members <= set(atoms) or group.representative_atom_id not in members or members & merged:
            _fail("Semantic merges must be disjoint groups of frozen atoms")
        if roles[group.representative_atom_id] == "excluded" or any(
                roles[v] != "excluded" for v in members - {group.representative_atom_id}):
            _fail("Only the representative remains selected; merged members retain excluded decisions")
        expected = {identity: atoms[identity]["conditions"] for identity in members}
        if group.conditions_by_member != expected:
            _fail("Merging cannot erase or silently change source conditions")
        merged.update(members)
    return result


def _core_review_source_coverage(material, findings):
    """Count exact atom/criterion support, never a whole group's blanket verdict.

    A partially grounded group can leave checks open only when its references
    belong to papers in that group. Other sections provide context, not exact
    support. Single-atom wrong-source and wholly ungrounded findings still fail.
    """
    atom_sources = {atom["atom_id"]: {
        ref for source in material["sources"] if source.get("paper_id") == atom.get("paper_id")
        for ref in (source.get("paper_id"), source.get("source_ref"), atom.get("section_id")) if ref}
        for atom in material["atoms"]}
    paper_by_atom = {atom["atom_id"]: atom.get("paper_id") for atom in material["atoms"]}
    accepted = {key: set() for key in ("source_semantics", "unit_conditions")}
    examined = {key: set() for key in accepted}
    ungrounded = {key: set() for key in accepted}
    for finding in findings:
        if finding.criterion not in accepted:
            continue
        atoms, refs = set(finding.atom_ids), set(finding.source_refs)
        if finding.verdict == "needs_revision":
            examined[finding.criterion].update(atoms)
            continue
        supported = {atom for atom in atoms if refs & atom_sources.get(atom, set())}
        missing = atoms - supported
        if missing:
            papers = {paper_by_atom.get(atom) for atom in atoms}
            group_refs = {ref for source in material["sources"] if source.get("paper_id") in papers
                          for ref in (source.get("paper_id"), source.get("source_ref"),
                                      *(s.get("section_id") for s in source["sections"])) if ref}
            if len(atoms) < 2 or not supported or not refs <= group_refs:
                _fail("Source-semantic acceptance must cite each atom's corresponding source material")
        elif not refs:
            _fail("Source-semantic acceptance must cite each atom's corresponding source material")
        accepted[finding.criterion].update(supported)
        examined[finding.criterion].update(supported)
        ungrounded[finding.criterion].update(missing)
    unresolved = {key: values - examined[key] for key, values in ungrounded.items()}
    return accepted, unresolved, atom_sources


def core_review_checklist(material):
    """The reviewer and validator share the same per-atom source obligations."""
    _,_,sources=_core_review_source_coverage(material,[])
    items=CoreSetDraft.model_validate(material['core_set']).items
    return {'per_candidate':[{'atom_id':i.atom_id,'proposed_role':i.role,'criterion':'relevance'} for i in items],
            'per_core':[{'atom_id':i.atom_id,'criterion':criterion,'source_material_refs':sorted(sources.get(i.atom_id,set()))}
                        for i in items if i.role=='core' for criterion in ('source_semantics','unit_conditions')],
            'portfolio_criteria':['deduplication','coverage'],
            'unit_conditions_instruction':'For qualitative claims assess applicability and measurement boundaries; never invent numerical units.'}


def validate_core_review(raw, packet):
    material = _material(packet, "core_review")
    result = CoreSetReview.model_validate(raw)
    draft = CoreSetDraft.model_validate(material["core_set"])
    known = {v.atom_id for v in draft.items}
    core = {v.atom_id for v in draft.items if v.role == "core"}
    refs = _source_refs(material)
    seen, criteria = set(), set()
    for item in result.findings:
        _subset(item.atom_ids, known, "Review atom references")
        allowed_refs = refs | {v["candidate_id"] for v in material["candidates"]} if item.criterion in {"relevance", "coverage"} else refs
        _subset(item.source_refs, allowed_refs, "Review source references")
        seen.update(item.atom_ids)
        criteria.add(item.criterion)
    negative = any(item.verdict == 'needs_revision' for item in result.findings)
    if result.verdict == 'needs_revision' and negative:
        return result  # Independent negative evidence suffices to require revision, never acceptance.
    semantically_checked, unresolved, _ = _core_review_source_coverage(material, result.findings)
    if any(unresolved.values()):
        _fail("Source-semantic acceptance must cite each atom's corresponding source material")
    if criteria != set(CRITERIA) or seen != known:
        _fail("Independent Review must cover the complete candidate set and rubric")
    negative = any(item.verdict == "needs_revision" for item in result.findings)
    if (result.verdict == "accepted") == negative:
        _fail("Review verdict differs from its findings")
    if result.verdict == "accepted":
        if any(not core <= checked for checked in semantically_checked.values()):
            _fail("Core semantics and units need independent source-backed findings")
        for atom in material["atoms"]:
            if atom["atom_id"] not in core:
                continue
            sections = [section for source in material["sources"] if source.get("paper_id") == atom.get("paper_id")
                        for section in source["sections"] if section.get("section_id") == atom.get("section_id")]
            if not atom.get("quote") or not any(atom["quote"] in section.get("text", "") for section in sections):
                _fail("Missing source semantics requires revision, not source-fidelity-only acceptance")
    return result


def exploration_origin_refs(material):
    """Origin context is visible evidence, never independent replication."""
    target = material['target']['atom_id']
    papers = {atom['paper_id'] for atom in material['atoms'] if atom['atom_id'] == target}
    return _source_refs({'sources': [source for source in material['sources'] if source.get('paper_id') in papers]})


def exploration_coverage_diagnostics(result):
    """Retain an incomplete opinion without promoting its ungrounded details."""
    return [{'relation': item.relation, 'code': 'found_without_evidence_refs',
             'scientific_support': False, 'next_action': 'continue_targeted_exploration'}
            for item in result.relation_coverage if item.status == 'found' and not item.evidence_refs]


def exploration_unavailable_sources(material):
    """Use only target-bound, system-verified acquisition dispositions in the packet.

    The material builder verifies the underlying HTTP receipt; publication also
    compares this entire packet to fresh database materials. This is not a read
    or scientific evidence and cannot resolve pending/unknown work.
    """
    target, trace = material['target'], material['exploration']
    unavailable = set()
    for item in trace.get('limitations', []):
        value = item.get('outcome', {})
        saved = value.get('evidence_target', {})
        if (item.get('reason') == 'source_read_failed' and item.get('read_ref')
                and value.get('protocol') == 'atom-source-unavailable/v1'
                and value.get('status') == 'source_unavailable'
                and value.get('disposition') == 'skip_for_this_search'
                and value.get('scientific_acceptance') is False and value.get('user_material_required') is False
                and value.get('source_ref') and value.get('download_job_id') and value.get('source_job_id') and value.get('receipt_sha256')
                and all(saved.get(key) == expected for key, expected in target.items())
                and any(need.get('need_id') == saved.get('need_id')
                        and need.get('original_target_sha256') == digest(saved)
                        for need in trace.get('reuse_manifest', {}).get('needs', []))):
            unavailable.add(value['source_ref'])
    return unavailable


def validate_exploration(raw, packet):
    material = _material(packet, "core_exploration")
    result = CoreExplorationAssessment.model_validate(raw)
    target, trace = material["target"], material["exploration"]
    if material.get("exploration_contract") == "core-exploration/v2":
        if result.verdict == "technical_wait":
            _fail("Technical waiting belongs to execution state, not scientific exploration")
        relations = [item.relation for item in result.relation_coverage]
        if len(relations) != 4 or set(relations) != {"support", "counterexample", "boundary", "extension"}:
            _fail("Core Exploration v2 needs one coverage decision for every relation dimension")
        visible = {v["query_ref"] for v in trace.get("queries", [])}
        visible |= {v["read_ref"] for v in trace.get("reads", [])}
        visible |= {v["fact_ref"] for v in trace.get("facts", [])}
        visible |= exploration_origin_refs(material)
        if any(not set(item.evidence_refs) <= visible for item in result.relation_coverage):
            _fail("Relation coverage evidence must come from this exact exploration trace or target's origin material")
        if result.verdict != 'needs_more' and exploration_coverage_diagnostics(result):
            _fail("A found relation dimension needs exact evidence references")
    core = {v["atom_id"] for v in material["core_set"]["items"] if v["role"] == "core"}
    if result.atom_id != target["atom_id"] or result.atom_id not in core:
        _fail("Assessment must concern this exact selected core")
    collections = {}
    for plural, field in (("queries", "query_ref"), ("reads", "read_ref"),
                          ("facts", "fact_ref"), ("reviews", "review_ref")):
        collections[plural] = {v[field]: v for v in trace[plural]}
        _subset(getattr(result, field + "s"), collections[plural], "Exploration " + plural)
    technical = trace.get("pending") or trace.get("unknown") or trace.get("technical_failures")
    technical = technical or any(v.get("status") in {"pending", "running", "unknown", "failed"}
                                 for group in ("queries", "reads") for v in trace[group])
    if technical and result.verdict != "technical_wait":
        _fail("Technical or unknown work cannot establish scientific exploration")
    if result.verdict in {"sufficient", "gap"}:
        # The frozen packet binds the entire exploration, independently of the
        # model's optional citations. Never invent model-authored references.
        if not collections['queries']:
            _fail("Exploration conclusions require actual target-bound searches")
        if result.verdict == "gap":
            reads = [collections["reads"][identity] for identity in result.read_refs]
            unavailable = exploration_unavailable_sources(material)
            for query_ref in collections['queries']:
                for hit_id in collections["queries"][query_ref].get("hit_ids", []):
                    dispositions = [item for item in trace["candidate_dispositions"]
                                    if item.get("hit_id") == hit_id and query_ref in item.get("query_refs", [])]
                    if len(dispositions) != 1:
                        _fail("A gap needs a verified complete disposition for each returned candidate")
                    disposition = dispositions[0]
                    if disposition["relevant"] and not ({hit_id, disposition.get('canonical_hit_id')} & unavailable) and not any(
                            read.get("source_ref") in {hit_id, disposition.get("canonical_hit_id")}
                            or read.get("source_key") and read["source_key"] == disposition.get("source_key")
                            for read in reads):
                        _fail("Relevant unread or failed sources are not an empty evidence gap")
        for identity in result.fact_refs:
            fact = collections["facts"][identity]
            # The system already binds each fact to its exact Review. A second
            # model-authored ID list is optional citation detail, not authority.
            matching = [review for review in collections["reviews"].values()
                        if fact.get("review_id") and review.get("review_id") == fact["review_id"]
                        and review.get("target_kind") == "cross_relation"
                        and review.get("reviewer") == "independent-critic/v1"
                        and review.get("review_verdict", review.get("verdict")) in {"accepted", "accepted_with_limits"}]
            if fact.get("actual_relation") not in {"supports", "contradicts", "bounds", "extends"} or len(matching) != 1:
                _fail("Scientific facts require their independent relation Review")
    if result.verdict == "sufficient" and not result.fact_refs:
        _fail("Sufficiency needs reviewed evidence, not a source-fidelity status")
    if result.verdict == "gap":
        if result.gap is None or not result.limitations:
            _fail("A gap needs explored scope, rationale and explicit non-factual limitations")
    # Optional uncertainty detail does not override the explicit verdict.
    # Incomplete/technical assessments remain blocked by the portfolio Gate.
    if result.verdict == "needs_more" and not result.next_searches:
        _fail("Further exploration needs an explicit unresolved search direction")
    return result


def output_schema(kind, packet):
    material = _material(packet, kind)
    schema = MODELS[kind].model_json_schema()
    portfolio = material.get("core_portfolio")
    if kind == 'core_draft':
        identities = [a['atom_id'] for a in material['atoms']]
        schema['properties']['items'].update(minItems=len(identities), maxItems=len(identities), allOf=[
            {'contains': {'properties': {'atom_id': {'const': identity}}, 'required': ['atom_id'], 'additionalProperties': True}}
            for identity in identities])
        if portfolio is not None:
            schema['properties']['items']['allOf'].append({'contains': {'properties': {'role': {'const': 'core'}},
                'required': ['role'], 'additionalProperties': True}, 'minContains': 1, 'maxContains': portfolio['max_core_atoms']})
    if kind == "core_exploration" and material.get("exploration_contract") == "core-exploration/v2":
        schema['description'] = ('Independently assess this target. needs_more preserves an incomplete judgment and requires '
            'next_searches; missing citations in coverage remain unresolved and grant no support. For sufficient/gap, '
            'every found dimension needs exact evidence_refs. Origin material is context, not independent replication. '
            'Verified unavailable sources may limit a qualified gap; never treat them as read evidence or proof of absence, '
            'and never request user-provided papers. Preserve access and partial-search limitations. '
            'Unknown or unfinished work remains a technical blocker.')
        schema["properties"]["verdict"]["enum"] = ["sufficient", "gap", "needs_more"]
        coverage = schema["properties"]["relation_coverage"]
        coverage["minItems"] = coverage["maxItems"] = 4
        coverage['allOf'] = [{'contains': {'properties': {'relation': {'const': name}}, 'required': ['relation'], 'additionalProperties': True}}
                             for name in ('support', 'counterexample', 'boundary', 'extension')]
        trace = material['exploration']
        visible = exploration_origin_refs(material) | {item[field] for group,field in
            (('queries','query_ref'),('reads','read_ref'),('facts','fact_ref')) for item in trace.get(group,[])}
        schema['$defs']['RelationCoverage']['properties']['evidence_refs']['items']['enum'] = sorted(visible)
    trace = material.get("exploration", {})
    refs = {"candidate_id": [v["candidate_id"] for v in material["candidates"]],
            "candidate_ids": [v["candidate_id"] for v in material["candidates"]],
            "atom_id": [v["atom_id"] for v in material["atoms"]],
            "representative_atom_id": [v["atom_id"] for v in material["atoms"]],
            "member_ids": [v["atom_id"] for v in material["atoms"]],
            "atom_ids": [v["atom_id"] for v in material["atoms"]],
            "rq_id": packet["review_packet"]["allowed_rq_ids"],
            "rq_ids": packet["review_packet"]["allowed_rq_ids"],
            "source_refs": sorted(_source_refs(material) | {v["candidate_id"] for v in material["candidates"]})}
    for plural, field in (("queries", "query_ref"), ("reads", "read_ref"),
                          ("facts", "fact_ref"), ("reviews", "review_ref")):
        refs[field + "s"] = [v[field] for v in trace.get(plural, [])]
    if kind == "core_exploration":
        refs["atom_id"] = [material["target"]["atom_id"]]
        schema['allOf'] = [{'if': {'properties': {'verdict': {'const': 'needs_more'}}, 'required': ['verdict']},
                            'then': {'properties': {'next_searches': {'minItems': 1}}, 'required': ['next_searches']}}]
    def visit(value):
        if not isinstance(value, dict):
            return
        for key, field in value.get("properties", {}).items():
            if key in refs:
                target = field.get("items", field)
                target.update(type="string", enum=refs[key])
            elif key == "conditions_by_member":
                field["propertyNames"] = {"enum": refs["atom_id"]}
        for child in value.values():
            if isinstance(child, dict):
                visit(child)
            elif isinstance(child, list):
                for item in child:
                    visit(item)
    visit(schema)
    return schema
