from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from edara.framework.policy.topic_core_contracts import (
    CRITERIA, CoreSetDraft, assertion_content_key, binding, build_packet, output_schema,
    validate_core_review, validate_core_set, validate_exploration, validate_selection,
)


def topic():
    return {"topic": "An open research question", "questions": [
        {"rq_id": "rq-1", "question": "When does the mechanism hold?"},
        {"rq_id": "rq-2", "question": "OUTSIDE QUESTION"}],
        "scope_rq_ids": ["rq-1"], "required_rq_ids": ["rq-1"],
        "old_idea": "OLD IDEA MUST NOT ENTER"}


def atom(identity="a1", condition="temperature 10 C"):
    return {"evidence_id": identity, "content_hash": digest(identity), "paper_id": "p1",
            "raw_sha256": digest("pdf"), "section_id": "s1", "text_sha256": digest("SOURCE QUOTE"),
            "claim": "A conditional mechanism", "quote": "SOURCE QUOTE",
            "payload": {"mechanism": "The mechanism", "conditions": [condition],
                        "measurement": "a rate in seconds", "expected_effect": "A changed response",
                        "old_method": "OLD METHOD MUST NOT ENTER"},
            "reviews": [{"verdict": "old artifact approval"}]}


def source():
    return {"paper_id": "p1", "source_ref": "source-1", "raw_sha256": digest("pdf"),
            "title": "A source", "sections": [{"section_id": "s1", "text": "SOURCE QUOTE",
                                               "text_sha256": digest("SOURCE QUOTE"),
                                               "old_review": "OLD REVIEW MUST NOT ENTER"}],
            "source_fidelity": [{"review_id": "fidelity-1", "reviewer": "rule-source-fidelity/v1",
                                  "verdict": "accepted_with_limits",
                                  "findings": [{"code": "semantic_support_not_reviewed",
                                                "message": "Quote match is not scientific acceptance."}]}],
            "idea": {"hypothesis": "OLD IDEA MUST NOT ENTER"}}


def draft(ids=("a1",), *, portfolio_gaps=()):
    return {"items": [{"atom_id": identity, "role": "core", "reason": "Answers the scoped question",
                       "rq_ids": ["rq-1"], "limitations": []} for identity in ids],
            "merges": [], "coverage_gaps": [], "portfolio_gaps": list(portfolio_gaps)}


def packet(kind="core_draft", *, atoms=None, core_set=None, **kwargs):
    return build_packet(kind=kind, topic=topic(), round_id="round-1",
                        atoms=atoms or [atom()], sources=[source()], core_set=core_set, **kwargs)


def review():
    return {"verdict": "accepted", "findings": [
        {"criterion": criterion, "atom_ids": ["a1"], "verdict": "accepted",
         "reason": "An independent scoped finding", "source_refs": ["s1"]}
        for criterion in CRITERIA]}


def exploration_fixture():
    target = {"atom_id": "a1", "atom_sha256": digest("a1"), "proposition": "A conditional mechanism",
              "mechanism": "The mechanism", "conditions": ["temperature 10 C"],
              "measurement": "a rate in seconds"}
    h = digest(target)
    trace = {"queries": [{"query_ref": "q1", "target_sha256": h, "status": "done",
                           "query": "A scoped search", "hit_ids": ["source-1"]}],
             "reads": [{"read_ref": "read1", "target_sha256": h, "status": "done", "paper_id": "p1"}],
             "facts": [{"fact_ref": "fact1", "target_sha256": h, "evidence_id": "statement-1",
                        "actual_relation": "supports", "review_id": "review1", "limitations": ["Limited conditions"]}],
             "reviews": [{"review_ref": "review1", "review_id": "review1", "target_sha256": h,
                          "verdict": "accepted_with_limits", "reviewer": "independent-critic/v1",
                          "target_kind": "cross_relation"}],
             "pending": False, "unknown": False}
    result = {"atom_id": "a1", "verdict": "sufficient", "query_refs": ["q1"],
              "read_refs": ["read1"], "fact_refs": ["fact1"], "review_refs": ["review1"],
              "reason": "Enough to proceed within the stated boundary", "developments": ["A later test"],
              "applicability": ["The measured setting"], "limitations": ["Limited conditions"],
              "gap": None, "next_searches": []}
    return target, trace, result


def exploration_packet(target, trace):
    return packet("core_exploration", core_set={"core_set_id": "set-1", "draft": draft()},
                  target=target, exploration=trace)


def _coverage_packet(target, trace):
    return packet("core_exploration", core_set={"core_set_id": "set-1", "draft": draft()},
                  target=target, exploration=trace,
                  core_portfolio={"protocol":"edara.research-scope/focused-v1",
                                  "target_min_core_atoms":10, "max_core_atoms":20})


def test_system_packet_excludes_old_artifacts_and_out_of_scope_questions():
    p = packet()
    text = str(p)
    assert "OLD IDEA" not in text and "OLD METHOD" not in text and "OLD REVIEW" not in text
    assert "OUTSIDE QUESTION" not in text
    assert p["review_packet"]["allowed_rq_ids"] == ["rq-1"]
    assert "semantic_support_not_reviewed" in text
    b = binding(p)
    assert b["round_id"] == "round-1" and b["packet_sha256"]
    assert not {"packet_id", "packet_sha256", "round_id"} & set(CoreSetDraft.model_json_schema()["properties"])
    changed = deepcopy(p)
    changed["review_packet"]["artifact"]["atoms"][0]["claim"] = "Changed claim"
    with pytest.raises(FrameworkError):
        binding(changed)


@pytest.mark.parametrize("fault", [None, "missing", "duplicate", "foreign"])
def test_reading_selection_preserves_every_paper_disposition(fault):
    candidates = [{"hit_id": identity, "title": identity, "old_review": "DROP"} for identity in ("p1", "p2", "p3", "p4")]
    p = packet("paper_selection", candidates=candidates)
    raw = {"items": [{"candidate_id": identity, "verdict": verdict, "reason": "Explicit per-paper decision",
                      "limitations": ["Retain unresolved retrieval limits"]}
                     for identity, verdict in zip(("p1", "p2", "p3", "p4"),
                                                   ("accepted", "supporting", "rejected", "deferred"))]}
    if fault == "missing":
        raw["items"].pop()
    elif fault == "duplicate":
        raw["items"][1]["candidate_id"] = "p1"
    elif fault == "foreign":
        raw["items"][1]["candidate_id"] = "outside"
    if fault:
        with pytest.raises(FrameworkError):
            validate_selection(raw, p)
    else:
        result = validate_selection(raw, p)
        assert [i.verdict for i in result.items] == ["accepted", "supporting", "rejected", "deferred"]
        Draft202012Validator(output_schema("paper_selection", p)).validate(raw)


def test_core_count_has_soft_floor_and_hard_ceiling():
    portfolio = {"protocol": "edara.research-scope/focused-v1",
                 "target_min_core_atoms": 10, "max_core_atoms": 20}
    ids = tuple("a" + str(i) for i in range(20))
    p = packet(atoms=[atom(identity) for identity in ids], core_portfolio=portfolio)
    assert len(validate_core_set(draft(ids), p).items) == 20
    with pytest.raises(FrameworkError, match="hard atom ceiling"):
        validate_core_set(draft(tuple([*ids, "a20"])), packet(
            atoms=[atom(identity) for identity in [*ids, "a20"]], core_portfolio=portfolio))
    low = tuple("a" + str(i) for i in range(9))
    low_packet = packet(atoms=[atom(identity) for identity in low], core_portfolio=portfolio)
    with pytest.raises(FrameworkError, match="target floor"):
        validate_core_set(draft(low), low_packet)
    gap = {"dimension": "core_count", "target_min": 10, "reason": "Only nine nonredundant sources"}
    assert len(validate_core_set(draft(low, portfolio_gaps=[gap]), low_packet).items) == 9


@pytest.mark.parametrize("fault", ["empty_core", "missing_atom", "duplicate", "outside_rq", "uncovered_rq"])
def test_core_set_requires_complete_partition_and_explicit_rq_coverage(fault):
    p = packet(atoms=[atom("a1"), atom("a2")])
    raw = draft(("a1", "a2"))
    if fault == "empty_core":
        for item in raw["items"]:
            item["role"] = "context"
    elif fault == "missing_atom":
        raw["items"].pop()
    elif fault == "duplicate":
        raw["items"][1]["atom_id"] = "a1"
    elif fault == "outside_rq":
        raw["items"][0]["rq_ids"] = ["rq-2"]
    else:
        for item in raw["items"]:
            item["rq_ids"] = []
    with pytest.raises(FrameworkError):
        validate_core_set(raw, p)


@pytest.mark.parametrize("erase", [False, True])
def test_semantic_merge_retains_each_distinct_condition(erase):
    p = packet(atoms=[atom("a1"), atom("a2", "temperature 20 C")])
    raw = draft(("a1", "a2"))
    raw["items"][1]["role"] = "excluded"
    raw["merges"] = [{"representative_atom_id": "a1", "member_ids": ["a1", "a2"],
                       "equivalence_reason": "One proposed mechanism with preserved source cases",
                       "conditions_by_member": {"a1": ["temperature 10 C"], "a2": ["temperature 20 C"]},
                       "condition_equivalence_reason": "Different temperatures remain explicit limits; Review must assess equivalence."}]
    if erase:
        raw["merges"][0]["conditions_by_member"]["a2"] = ["temperature 10 C"]
        with pytest.raises(FrameworkError):
            validate_core_set(raw, p)
    else:
        assert validate_core_set(raw, p).merges[0].conditions_by_member["a2"] == ["temperature 20 C"]
    assert assertion_content_key({"mechanism": "M", "conditions": ["10 C"]}) != assertion_content_key(
        {"mechanism": "M", "conditions": ["20 C"]})


@pytest.mark.parametrize("fault", [None, "missing_dimension", "foreign_ref", "negative_overall_pass",
                                   "missing_semantics", "fidelity_only"])
def test_independent_core_review_requires_semantics_and_whole_rubric(fault):
    p = packet("core_review", core_set=draft())
    raw = review()
    if fault == "missing_dimension":
        raw["findings"].pop()
    elif fault == "foreign_ref":
        raw["findings"][0]["source_refs"] = ["outside-source"]
    elif fault == "negative_overall_pass":
        raw["findings"][0]["verdict"] = "needs_revision"
    elif fault == "missing_semantics":
        raw["findings"][0]["atom_ids"] = []
    elif fault == "fidelity_only":
        p = build_packet(kind="core_review", topic=topic(), round_id="round-1", atoms=[atom()],
                         sources=[{**source(), "sections": []}], core_set=draft())
        for item in raw["findings"]:
            item["source_refs"] = ["p1"]
    if fault:
        with pytest.raises(FrameworkError):
            validate_core_review(raw, p)
    else:
        assert validate_core_review(raw, p).verdict == "accepted"
        Draft202012Validator(output_schema("core_review", p)).validate(raw)


def test_missing_source_semantics_is_a_review_revision_not_fabricated_acceptance():
    p = build_packet(kind="core_review", topic=topic(), round_id="round-1", atoms=[atom()],
                     sources=[{**source(), "sections": []}], core_set=draft())
    raw = review()
    raw["verdict"] = "needs_revision"
    for finding in raw["findings"]:
        finding.update(verdict="needs_revision", source_refs=[])
    assert validate_core_review(raw, p).verdict == "needs_revision"


def test_one_reviewed_relation_can_support_scoped_sufficiency_without_four_type_quota():
    target, trace, raw = exploration_fixture()
    p = exploration_packet(target, trace)
    result = validate_exploration(raw, p)
    assert result.verdict == "sufficient" and len(result.fact_refs) == 1
    Draft202012Validator(output_schema("core_exploration", p)).validate(raw)


@pytest.mark.parametrize('verdict', ['sufficient', 'gap'])
def test_cited_facts_use_exact_packet_reviews_without_duplicate_model_transcription(verdict):
    target, trace, raw = exploration_fixture()
    trace['reads'][0]['source_ref'] = 'source-1'
    trace['candidate_dispositions'] = [{'disposition_ref': 'd1', 'target_sha256': digest(target),
        'hit_id': 'source-1', 'query_refs': ['q1'], 'relevant': True, 'reason': 'Read this source',
        'screen_job_id': 'screen1', 'screen_result_sha256': digest('screen1')}]
    raw.update(verdict=verdict, review_refs=[])
    if verdict == 'gap':
        raw['gap'] = {'explored_scope': 'The recorded target and sources',
            'exploration_basis': 'Reviewed evidence leaves a bounded uncertainty',
            'unresolved_question': 'Whether the effect transfers to other conditions',
            'not_established': ['No general effect has been established']}
    result = validate_exploration(raw, exploration_packet(target, trace))
    assert result.model_dump(mode='json') == raw


@pytest.mark.parametrize('fault', ['missing', 'different_review', 'fidelity', 'rejected',
                                   'ambiguous', 'foreign_explicit_ref'])
def test_fact_review_binding_does_not_infer_missing_or_invalid_independent_reviews(fault):
    target, trace, raw = exploration_fixture()
    raw['review_refs'] = []
    if fault == 'missing':
        trace['reviews'] = []
    elif fault == 'different_review':
        trace['reviews'][0]['review_id'] = 'another-review'
    elif fault == 'fidelity':
        trace['reviews'][0].update(reviewer='rule-source-fidelity/v1', target_kind='evidence')
    elif fault == 'rejected':
        trace['reviews'][0]['verdict'] = 'rejected'
    elif fault == 'ambiguous':
        trace['reviews'].append({**trace['reviews'][0], 'review_ref': 'duplicate-ref'})
    else:
        raw['review_refs'] = ['foreign']
    with pytest.raises(FrameworkError):
        validate_exploration(raw, exploration_packet(target, trace))


def test_core_exploration_requires_relation_coverage_ledger():
    target, trace, raw = exploration_fixture()
    with pytest.raises(FrameworkError, match="every relation dimension"):
        validate_exploration(raw, _coverage_packet(target, trace))
    raw["relation_coverage"] = [
        {"relation":"support", "status":"found", "evidence_refs":["q1"], "reason":"Direct support"},
        {"relation":"counterexample", "status":"not_observed", "evidence_refs":[], "reason":"None found"},
        {"relation":"boundary", "status":"found", "evidence_refs":["read1"], "reason":"Observed boundary"},
        {"relation":"extension", "status":"not_applicable", "evidence_refs":[], "reason":"Outside claim"},
    ]
    assert len(validate_exploration(raw, _coverage_packet(target, trace)).relation_coverage) == 4
    raw["relation_coverage"][0]["evidence_refs"] = []
    with pytest.raises(FrameworkError, match="found relation"):
        validate_exploration(raw, _coverage_packet(target, trace))


@pytest.mark.parametrize("fault", ["wrong_target", "unknown", "pending", "missing_queries",
                                   "missing_facts", "wrong_review", "fidelity_review", "foreign_fact"])
def test_exploration_cannot_bypass_exact_target_or_independent_relation_review(fault):
    target, trace, raw = exploration_fixture()
    if fault == "wrong_target":
        trace["queries"][0]["target_sha256"] = "0" * 64
        with pytest.raises(FrameworkError):
            exploration_packet(target, trace)
        return
    if fault in {"unknown", "pending"}:
        trace[fault] = True
    elif fault == "missing_queries":
        trace["queries"] = []
    elif fault == "missing_facts":
        raw["fact_refs"] = []
    elif fault == "wrong_review":
        trace["reviews"][0]["review_id"] = "another-review"
    elif fault == "fidelity_review":
        trace["reviews"][0].update(reviewer="rule-source-fidelity/v1", target_kind="evidence")
    elif fault == "foreign_fact":
        raw["fact_refs"] = ["foreign"]
    with pytest.raises(FrameworkError):
        validate_exploration(raw, exploration_packet(target, trace))


@pytest.mark.parametrize("fault", [None, "unread_hits", "no_limits", "no_gap_basis"])
def test_scoped_gap_requires_exploration_and_explicit_non_factual_limits(fault):
    target, trace, raw = exploration_fixture()
    trace.update(reads=[], facts=[], reviews=[])
    trace["queries"][0]["hit_ids"] = []
    raw.update(verdict="gap", read_refs=[], fact_refs=[], review_refs=[],
               gap={"explored_scope": "The frozen target within recorded search coverage",
                    "exploration_basis": "Recorded query returned no eligible source",
                    "unresolved_question": "Whether the mechanism transfers",
                    "not_established": ["No positive finding has been established"]})
    if fault == "unread_hits":
        trace["queries"][0]["hit_ids"] = ["unread"]
    elif fault == "no_limits":
        raw["limitations"] = []
    elif fault == "no_gap_basis":
        raw["gap"] = None
    p = exploration_packet(target, trace)
    if fault:
        with pytest.raises(FrameworkError):
            validate_exploration(raw, p)
    else:
        assert validate_exploration(raw, p).verdict == "gap"


def test_pending_receipts_remain_technical_wait_and_do_not_establish_a_gap():
    target, trace, raw = exploration_fixture()
    trace["pending"] = True
    raw.update(verdict="technical_wait", gap=None)
    assert validate_exploration(raw, exploration_packet(target, trace)).verdict == "technical_wait"


@pytest.mark.parametrize('verdict', ['sufficient', 'needs_more', 'technical_wait'])
def test_structured_uncertainty_does_not_replace_the_explicit_verdict(verdict):
    target, trace, raw = exploration_fixture()
    raw.update(verdict=verdict,
        gap={'explored_scope': 'Recorded source conditions',
             'exploration_basis': 'The receipts delimit the available evidence',
             'unresolved_question': 'Whether the effect transfers',
             'not_established': ['No transfer outcome has been established']},
        next_searches=['Find independent transfer measurements'] if verdict == 'needs_more' else [])
    if verdict == 'technical_wait':
        trace['unknown'] = True
    packet = exploration_packet(target, trace)
    assert validate_exploration(raw, packet).model_dump(mode='json') == raw
    if verdict == 'needs_more':
        raw['next_searches'] = []
        with pytest.raises(FrameworkError, match='explicit unresolved search direction'):
            validate_exploration(raw, packet)
    if verdict == 'technical_wait':
        raw['verdict'] = 'gap'
        with pytest.raises(FrameworkError, match='Technical or unknown work'):
            validate_exploration(raw, packet)


def test_semantic_review_cannot_cite_an_unrelated_in_scope_paper():
    other = {"paper_id": "p2", "source_ref": "source-2", "title": "Another source", "sections": []}
    p = build_packet(kind="core_review", topic=topic(), round_id="round-1", atoms=[atom()],
                     sources=[source(), other], core_set=draft())
    raw = review()
    raw["findings"][0]["source_refs"] = ["source-2"]
    with pytest.raises(FrameworkError):
        validate_core_review(raw, p)


def test_review_packet_does_not_silently_rewrite_a_frozen_core_rq():
    raw = draft()
    raw["items"][0]["rq_ids"] = ["rq-2"]
    with pytest.raises(FrameworkError):
        packet("core_review", core_set=raw)


def test_exploration_scope_keeps_full_set_binding_but_hides_other_core_and_idea():
    target, trace, _ = exploration_fixture()
    scoped_topic = {"topic": "A broad research field", "questions": [
        {"rq_id": "rq-1", "question": "Current core question"},
        {"rq_id": "rq-2", "question": "OTHER CORE QUESTION SECRET"}],
        "scope_rq_ids": ["rq-1", "rq-2"], "required_rq_ids": ["rq-1", "rq-2"],
        "old_idea": "OLD IDEA SECRET"}
    full = draft(("a1", "a2"))
    full["items"][1].update(rq_ids=["rq-2"], reason="OTHER CORE REASON SECRET")
    other_atom = {**atom("a2"), "paper_id": "p2", "quote": "OTHER CORE QUOTE SECRET"}
    other_source = {"paper_id": "p2", "sections": [{"section_id": "secret-section",
                                                   "text": "OTHER CORE SOURCE SECRET"}]}
    p = build_packet(kind="core_exploration", topic=scoped_topic, round_id="round-1",
                     atoms=[atom(), other_atom], sources=[source(), other_source],
                     candidates=[{"hit_id": "secret-hit", "title": "OTHER CANDIDATE SECRET"}],
                     core_set={"core_set_id": "set-full", "draft": full}, target=target, exploration=trace)
    assert p["core_set_id"] == "set-full"
    assert p["core_set_sha256"] == digest(CoreSetDraft.model_validate(full).model_dump(mode="json"))
    assert p["review_packet"]["allowed_rq_ids"] == ["rq-1"]
    assert all(word not in str(p) for word in ("OTHER CORE", "OLD IDEA", "OTHER CANDIDATE"))
    assert [a["atom_id"] for a in p["review_packet"]["artifact"]["atoms"]] == ["a1"]
    limited = build_packet(kind="core_exploration", topic=scoped_topic, round_id="round-1",
                          atoms=[atom()], sources=[source()], core_set={"core_set_id": "set-full", "draft": full},
                          target=target, exploration=trace)
    assert limited["core_set_sha256"] == p["core_set_sha256"]


def test_exploration_packet_preserves_rejected_and_insufficient_assessments_without_promoting_them():
    target, trace, raw = exploration_fixture()
    trace["assessments"] = [
        {"assessment_ref": "rejected-card", "evidence_id": "source-rejected",
         "target_sha256": digest(target), "actual_relation": "bounds", "review_verdict": "rejected",
         "reason": "The conditions are not comparable", "limitations": ["No accepted relation"]},
        {"assessment_ref": "insufficient-card", "evidence_id": "source-insufficient",
         "target_sha256": digest(target), "actual_relation": "insufficient", "review_verdict": "not_reviewed",
         "reason": "Shared terminology only", "limitations": ["No measured relation"]}]
    p = exploration_packet(target, trace)
    projected = p["review_packet"]["artifact"]["exploration"]
    assert len(projected["assessments"]) == 2
    assert len(projected["facts"]) == 1
    assert validate_exploration(raw, p).fact_refs == ("fact1",)
    raw["fact_refs"] = ["rejected-card"]
    with pytest.raises(FrameworkError):
        validate_exploration(raw, p)


@pytest.mark.parametrize("related", [False, True])
def test_gap_can_use_verified_irrelevance_but_not_unread_relevant_sources(related):
    target, trace, raw = exploration_fixture()
    trace.update(reads=[], facts=[], reviews=[])
    trace["candidate_dispositions"] = [{"disposition_ref": "screen-d1", "hit_id": "source-1",
        "canonical_hit_id": "source-1", "source_key": "family-1", "query_refs": ["q1"],
        "relevant": related, "reason": "Explicit target relevance assessment",
        "screen_job_id": "screen1", "screen_result_sha256": digest("verified-result"),
        "target_sha256": digest(target)}]
    raw.update(verdict="gap", read_refs=[], fact_refs=[], review_refs=[],
               gap={"explored_scope": "The frozen target", "exploration_basis": "All returned candidates were screened",
                    "unresolved_question": "Whether a direct source exists", "not_established": ["No direct fact"]})
    p = exploration_packet(target, trace)
    if related:
        with pytest.raises(FrameworkError):
            validate_exploration(raw, p)
    else:
        assert validate_exploration(raw, p).verdict == "gap"


def selected_papers():
    candidates = [{"candidate_id": "paper-accepted", "title": "Direct mechanism"},
                  {"candidate_id": "paper-supporting", "title": "Auxiliary measurement"},
                  {"candidate_id": "paper-rejected", "title": "Different condition"},
                  {"candidate_id": "paper-deferred", "title": "Pending accessible text"}]
    p = build_packet(kind="paper_selection", topic=topic(), round_id="round-1", candidates=candidates)
    return {"packet": p, "result": {"items": [
        {"candidate_id": item["candidate_id"], "verdict": verdict,
         "reason": "Frozen decision " + verdict, "limitations": []}
        for item, verdict in zip(candidates, ("accepted", "supporting", "rejected", "deferred"))]}}


def revision_feedback():
    rejected = review()
    rejected["verdict"] = "needs_revision"
    rejected["findings"][2].update(verdict="needs_revision", reason="Revise the research-question coverage")
    return {"round_id": "round-1", "previous_core_set_id": "set-rejected", "previous_draft": draft(),
            "review": rejected}


def test_core_packet_preserves_all_paper_dispositions_for_independent_coverage_review():
    selection = selected_papers()
    p = packet("core_review", core_set=draft(), paper_selection=selection)
    material = p["review_packet"]["artifact"]
    assert {item["verdict"] for item in material["paper_selection"]["items"]} == {
        "accepted", "supporting", "rejected", "deferred"}
    assert len(material["candidates"]) == 4
    raw = review()
    raw["findings"][2]["source_refs"] = ["paper-rejected"]
    assert validate_core_review(raw, p).verdict == "accepted"
    raw["findings"][0]["source_refs"] = ["paper-accepted"]
    with pytest.raises(FrameworkError):
        validate_core_review(raw, p)


@pytest.mark.parametrize("fault", ["round", "scope", "candidate", "incomplete"])
def test_paper_selection_context_cannot_escape_frozen_round_scope_or_coverage(fault):
    selection = selected_papers()
    if fault in {"round", "scope"}:
        selection["packet"] = build_packet(kind="paper_selection", topic=topic() if fault == "round" else {
            "topic": "Another question", "questions": [{"rq_id": "other", "question": "Outside"}]},
            round_id="other-round" if fault == "round" else "round-1",
            candidates=selection["packet"]["review_packet"]["artifact"]["candidates"])
    elif fault == "incomplete":
        selection["result"]["items"].pop()
    with pytest.raises(FrameworkError):
        packet(paper_selection=selection, **({"candidates": [{"candidate_id": "foreign"}]} if fault == "candidate" else {}))


def test_rejected_core_feedback_reaches_only_same_round_revision_author():
    p = packet(paper_selection=selected_papers(), revision_context=revision_feedback())
    assert p["review_packet"]["artifact"]["revision_context"]["review"]["verdict"] == "needs_revision"
    assert "Revise the research-question coverage" in str(p)
    independent = packet("core_review", core_set=draft(), paper_selection=selected_papers())
    assert "revision_context" not in str(independent)
    assert packet() == packet(paper_selection=None, revision_context=None)
    with pytest.raises(FrameworkError):
        packet("core_review", core_set=draft(), revision_context=revision_feedback())


@pytest.mark.parametrize("fault", ["round", "atoms", "accepted", "foreign_ref"])
def test_revision_context_cannot_smuggle_prior_scientific_scope_or_resample_acceptance(fault):
    context = revision_feedback()
    if fault == "round":
        context["round_id"] = "other-round"
    elif fault == "atoms":
        context["previous_draft"] = draft(("a1", "old-idea"))
    elif fault == "accepted":
        context["review"] = review()
    else:
        context["review"]["findings"][2]["source_refs"] = ["old-method"]
    with pytest.raises(FrameworkError):
        packet(revision_context=context)


def test_exploration_reuse_provenance_keeps_counts_but_cannot_substitute_for_search():
    target, trace, raw = exploration_fixture()
    trace["reuse_manifest"] = {"target_sha256": digest(target), "needs": [{
        "need_id": "old-need", "original_target_sha256": digest(target), "cumulative_rounds": 3,
        "cumulative_queries": 19, "cumulative_reads": 3, "costs": {"settled_microusd": 17},
        "rounds": [{"job_id": "old-job", "source_round_id": None, "result_sha256": digest("old")}]}]}
    p = exploration_packet(target, trace)
    assert p["review_packet"]["artifact"]["exploration"]["reuse_manifest"] == trace["reuse_manifest"]
    raw["query_refs"] = []
    trace["queries"] = []
    p = exploration_packet(target, trace)
    with pytest.raises(FrameworkError):
        validate_exploration(raw, p)
    trace["reuse_manifest"]["target_sha256"] = digest("another core")
    with pytest.raises(FrameworkError):
        exploration_packet(target, trace)


@pytest.mark.parametrize("identity",[{"unexpected":"identity"},["identity"],None,7," "])
def test_invalid_packet_identity_is_a_framework_error(identity):
    with pytest.raises(FrameworkError,match="distinct nonempty identities"):
        build_packet(kind="paper_selection",topic=topic(),round_id="round-1",
                     candidates=[{"candidate_id":identity,"title":"Invalid identity fixture"}])


@pytest.mark.parametrize('repeated', [False, True])
def test_core_partial_coverage_gap_survives_independent_review_packet(repeated):
    value=draft()
    value["coverage_gaps"]=[{"rq_id":"rq-1","reason":"This atom covers one condition but leaves another boundary unresolved."}]
    if repeated:
        value['coverage_gaps'].append({'rq_id':'rq-1','reason':'Independent cost measurement is also missing.'})
    assert validate_core_set(value,packet()).coverage_gaps[0].rq_id=="rq-1"
    scoped=packet("core_review",core_set={"core_set_id":"partial-core","draft":value})
    assert scoped["review_packet"]["artifact"]["core_set"]["coverage_gaps"]==value["coverage_gaps"]
    rejected=review()
    for finding in rejected["findings"]:finding["verdict"]="needs_revision"
    rejected["verdict"]="needs_revision"
    assert validate_core_review(rejected,scoped).verdict=="needs_revision"


@pytest.mark.parametrize("fault",["foreign_gap","empty_gap","foreign_core","empty_core_rq","uncovered_question"])
def test_core_partial_coverage_keeps_scope_and_explicit_gap_requirements(fault):
    value=draft()
    value["coverage_gaps"]=[{"rq_id":"rq-1","reason":"A remaining technical boundary"}]
    bound=packet()
    if fault=="foreign_gap":value["coverage_gaps"][0]["rq_id"]="rq-outside"
    elif fault=="empty_gap":value["coverage_gaps"][0]['rq_id']=' '
    elif fault=="foreign_core":value["items"][0]["rq_ids"]=["rq-outside"]
    elif fault=="empty_core_rq":value["items"][0]["rq_ids"]=[]
    else:
        expanded=topic()
        expanded["scope_rq_ids"]=["rq-1","rq-2"]
        expanded["required_rq_ids"]=["rq-1","rq-2"]
        bound=build_packet(kind="core_draft",topic=expanded,round_id="round-1",atoms=[atom()],sources=[source()])
    with pytest.raises(FrameworkError):
        validate_core_set(value,bound)


def test_late_unscreened_candidate_is_visible_but_cannot_be_an_empty_gap():
    target,trace,raw=exploration_fixture()
    trace['queries'][0]['hit_ids']=['late-hit']
    trace['deferred_candidates']=[{'hit_id':'late-hit','source_key':'late-source',
        'query_refs':['q1'],'status':'not_screened','target_sha256':digest(target),
        'screen_job_id':'original-screen','reason':'Returned after frozen screening'}]
    raw.update(verdict='gap',gap={'explored_scope':'The original frozen scope',
        'exploration_basis':'Original query and unchanged independent receipts',
        'unresolved_question':'A newly returned source has not been assessed',
        'not_established':['No conclusion for the late source']})
    p=exploration_packet(target,trace)
    assert 'late-hit' in str(p) and 'not_screened' in str(p)
    with pytest.raises(FrameworkError,match='complete disposition'):
        validate_exploration(raw,p)
    trace['deferred_candidates'][0]['relevant']=False
    with pytest.raises(FrameworkError):
        exploration_packet(target,trace)
