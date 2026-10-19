"""Scientific boundary acceptance through authorized tasks and saved responses.

Only initial question configuration is seeded directly. Sources, drafts, reviews,
dependencies and consumption all go through their public repository interfaces.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
import xml.etree.ElementTree as ET

import pytest
from langchain_core.messages import AIMessage, HumanMessage, message_to_dict, messages_to_dict

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import (AtomDraft, EvidenceGap, ParsedDocument, ParsedSpan,
    ParserIdentity, RelationDraft, ReviewItem, ScienceDraft, ScienceResult, SourceCandidate, StatementDraft)
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.providers.literature import normalize_arxiv, normalize_doi, normalize_search
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace


def setup_science(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("science", 100000)
    workspace.configure_account("fake")
    repo = workspace.create_run("literature_supported", "science")
    with workspace.transaction() as db:
        data = json.loads(db.execute("SELECT data FROM questions WHERE run_id=?", (repo.run_id,)).fetchone()[0])
        data["providers"] = ["crossref", "arxiv", "openalex", "semantic_scholar"]
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(data), repo.run_id))
    return repo


def add_question(repo, target="other"):
    with repo.workspace.transaction() as db:
        data = db.execute("SELECT data FROM questions WHERE run_id=? AND target_id='method'", (repo.run_id,)).fetchone()[0]
        db.execute("INSERT INTO questions(run_id,target_id,data) VALUES (?,?,?)", (repo.run_id, target, data))
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,224)",
                   (repo.run_id + ":target:" + target, "science", repo.run_id, 100000))
        gap = EvidenceGap(gap_id=repo.run_id + ":gap:" + target, target_id=target,
                          description="Confirm the applicability condition", needed_fact="condition C")
        db.execute("INSERT INTO science_gaps VALUES (?,?,?,?)", (repo.run_id, gap.gap_id, target, gap.model_dump_json()))


def saved(repo, task, operation, payload, *, kind="model", request=None):
    ledger = ResourceLedger(repo)
    operation = task.task_id + "/" + operation
    ledger.prepare(operation, task, request or {"fixture_operation": operation}, kind=kind)
    assert ledger.claim(operation).status == "granted"
    response = (message_to_dict(AIMessage(content=payload.model_dump_json(),
                 response_metadata={"simulation_cost_microusd": 20})) if kind == "model"
                else {"payload": payload, "simulation_cost_microusd": 20})
    ledger.receive(operation, response, 20)
    return operation


def authorize(repo, kind, target="method"):
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    draft = DecisionDraft(action="dispatch", role="reviewer" if kind == "review" else "evidence",
                           work_kind=kind, targets=(target,), reason="Address the current source-bound gap")
    observation = repo.observe()
    call = saved(repo, repo.root_task(), f"decision/{ordinal}", draft,
                 request=policy_request(repo, ordinal, observation))
    decision = repo.decide(ordinal, draft, observation, call)
    return repo.task(decision.task_ids[0])


def policy_request(repo, ordinal, observation):
    payload = {"role": "policy", "goal": repo.root_task().goal, "round_index": ordinal,
               "observation": observation.model_dump(mode="json"), "legal_actions": repo.legal_actions(observation)}
    return {"messages": messages_to_dict([HumanMessage(content=json.dumps(payload))])}


@pytest.mark.parametrize("tamper", ["observation", "round"])
def test_decision_cannot_rebind_the_observation_or_round_seen_by_policy(tmp_path, tamper):
    repo = setup_science(tmp_path)
    observed = repo.observe()
    draft = DecisionDraft(action="dispatch", role="evidence", work_kind="acquire", targets=("method",),
                           reason="Acquire evidence for the observed gap")
    operation = saved(repo, repo.root_task(), "policy-original", draft, request=policy_request(repo, 0, observed))
    changed = observed.model_copy(update={"goal": "Unseen replacement goal"}) if tamper == "observation" else observed
    ordinal = 1 if tamper == "round" else 0
    with pytest.raises(FrameworkError, match="actually prepared Policy observation"):
        repo.decide(ordinal, draft, changed, operation)
    assert len(repo.tasks()) == 1
    assert ResourceLedger(repo).row(operation)["consumed_by"] == ()
    decision = repo.decide(0, draft, observed, operation)
    assert len(decision.task_ids) == 1
    assert repo.decide(0, draft, observed, operation) == decision


def candidate(label="paper", *, provider="crossref", doi=None, arxiv_id=None, title="Method M"):
    doi = normalize_doi(doi or ("10.1234/" + label if provider == "crossref" else None))
    work, version = normalize_arxiv(arxiv_id)
    record_id = doi if provider == "crossref" else "https://arxiv.org/abs/" + arxiv_id if provider == "arxiv" else label
    return SourceCandidate(provider=provider, record_id=record_id, title=title, doi=doi, arxiv_id=work,
                           version=version,
                           pdf_url=f"https://fixtures.invalid/{label}.pdf")


def provider_reply(provider, candidates):
    if provider == "crossref":
        return {"message": {"items": [{"DOI": c.doi, "title": [c.title], "abstract": c.abstract,
            "link": [{"URL": c.pdf_url, "content-type": "application/pdf"}]} for c in candidates]}}
    if provider == "openalex":
        return {"results": [{"id": c.record_id, "display_name": c.title, "doi": c.doi,
            "best_oa_location": {"pdf_url": c.pdf_url}} for c in candidates]}
    if provider == "semantic_scholar":
        return {"data": [{"paperId": c.record_id, "title": c.title, "externalIds": {
            "DOI": c.doi, "ArXiv": (c.arxiv_id + (c.version or "")) if c.arxiv_id else None},
            "openAccessPdf": {"url": c.pdf_url}} for c in candidates]}
    namespace = "{http://www.w3.org/2005/Atom}"
    feed = ET.Element(namespace + "feed")
    for c in candidates:
        entry = ET.SubElement(feed, namespace + "entry")
        ET.SubElement(entry, namespace + "id").text = c.record_id
        ET.SubElement(entry, namespace + "title").text = c.title
        ET.SubElement(entry, namespace + "summary").text = c.abstract
        ET.SubElement(entry, namespace + "link", href=c.pdf_url, type="application/pdf")
        if c.doi:
            ET.SubElement(entry, "{http://arxiv.org/schemas/atom}doi").text = c.doi
    return ET.tostring(feed, encoding="unicode")


def search(repo, task, candidates, label="search", *, query="method M condition C"):
    provider = candidates[0].provider if candidates else "crossref"
    raw = provider_reply(provider, candidates)
    assert normalize_search(provider, raw) == candidates
    payload = {"provider": provider, "query": query, "raw": raw}
    call = saved(repo, task, label, payload, kind="search", request={"provider": provider, "query": query})
    return repo.record_search(task, call, candidates)


def parsed(*, uncertain=False, version="1", finding="Condition C holds; method M improves the measured score."):
    parts = ("Method M uses adaptive selection; applicability requires condition C.", finding,
             "Limitations: generalization outside the measured setting is untested.")
    text = "\n\n".join(parts)
    spans, start = [], 0
    for index, part in enumerate(parts):
        spans.append(ParsedSpan(key=f"p{index}", page=index + 1, start=start, end=start + len(part),
                     origin="ocr" if uncertain else "fixture", uncertain=uncertain,
                     context_keys=("p2",) if index == 1 else ()))
        start += len(part) + 2
    return ParsedDocument(parser=ParserIdentity(name="fixture", version=version, config={}, resources_sha256="a" * 64),
                          text=text, structure={"fixture": True}, spans=tuple(spans))


def add_document(repo, task, item=None, label="document", parse=None):
    item = item or candidate()
    result = search(repo, task, (item,), label="search/" + label)
    source = repo.add_source(task, item, result["search_id"])
    raw = ("%PDF-1.7\n" + label + "\n%%EOF").encode()
    response = {"source_id": source.source_id, "body_base64": base64.b64encode(raw).decode(),
                "sha256": hashlib.sha256(raw).hexdigest()}
    call = saved(repo, task, "fetch/" + label, response, kind="fetch",
                 request={"source_id": source.source_id, "url": item.pdf_url})
    doc = repo.record_document(task, source.source_id, raw, parse or parsed(), call)
    return source, doc, raw, call


def finish(repo, task, draft=None, label="result"):
    draft = draft or ScienceDraft(kind=task.work_kind, text="Acquired all available authorized material")
    # This is a logical simulation request, not live wire evidence. Preserve
    # exactly the fixture's existing reads; building context here would create
    # missing reads and hide tests of unread-source rejection.
    from edara.framework.context.builder import context_package
    package = repo.package(task)
    reads = {read.span_id for read in repo.science_reads(task.task_id)}
    readings = [{"ref": span.model_dump(mode="json"),
                 "text": repo.blobs.get(document.text)[span.start:span.end]}
                for document in repo.documents(task) for span in document.spans if span.span_id in reads]
    packet = {"kind": "task_package", "package": context_package(task, package).model_dump(mode="json"),
              "mandatory_spans": readings, "artifacts": repo.artifacts(task) if package.artifact_ids else []}
    call = saved(repo, task, label, draft, request={"task": task.model_dump(mode="json"),
        "provider_mode": "fake", "messages": messages_to_dict([HumanMessage(content=json.dumps(packet))])})
    result = ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,))
    return repo.submit(task, result), result


def extract(repo, target="method", document=None, relation="supports"):
    task = authorize(repo, "extract", target)
    spans = [s.span_id for doc in repo.documents(task) if document is None or doc.document_id == document.document_id for s in doc.spans]
    for span in set(spans) | set(repo.package(task).required_span_ids):
        repo.read_span(task, span)
    draft = ScienceDraft(kind="extract", text="Mechanism and measured finding are separate objects",
        atoms=(AtomDraft(key="a", mechanism="Method M uses adaptive selection", conditions=("condition C",),
                         effect="changes the measured score", limitations=("one setting",), span_ids=(spans[0],)),),
        statements=(StatementDraft(key="s", statement="Measured method effect under condition C",
                                   conditions=("condition C",), span_ids=(spans[1],)),),
        relations=(RelationDraft(key="r", atom_key="a", statement_key="s", relation=relation,
                                 reason="Measured effect applies to the stated condition"),), span_ids=tuple(spans))
    finish(repo, task, draft)
    return task


def review(repo, target="method", verdict="accepted"):
    task = authorize(repo, "review", target)
    package = repo.package(task)
    for span in package.required_span_ids:
        repo.read_span(task, span)
    draft = ScienceDraft(kind="review", text="Independent source-faithfulness assessment",
        reviews=tuple(ReviewItem(artifact_id=identity, verdict=verdict, reason="Original source was inspected",
                                span_ids=package.required_span_ids) for identity in package.review_artifact_ids))
    return task, draft


def reviewed_evidence(repo, target="method"):
    acquire = authorize(repo, "acquire", target)
    source, doc, _, _ = add_document(repo, acquire)
    finish(repo, acquire)
    author = extract(repo, target)
    reviewer, draft = review(repo, target)
    finish(repo, reviewer, draft)
    return author, reviewer, source, doc


def test_source_aliases_share_a_work_across_targets_but_not_title_only(tmp_path):
    repo = setup_science(tmp_path)
    add_question(repo)
    a, b = authorize(repo, "acquire"), authorize(repo, "acquire", "other")
    first = candidate("one", doi="https://doi.org/10.1234/METHOD")
    second = candidate("two", provider="openalex", doi="10.1234/method")
    source_a = repo.add_source(a, first, search(repo, a, (first,))["search_id"])
    source_b = repo.add_source(b, second, search(repo, b, (second,))["search_id"])
    assert source_a.source_id == source_b.source_id
    assert source_b.revision == 2
    unrelated = candidate("unrelated", doi="10.1234/unrelated", title=first.title)
    distinct = repo.add_source(a, unrelated, search(repo, a, (unrelated,), "another-search")["search_id"])
    assert distinct.source_id != source_a.source_id
    assert {s["source_id"] for s in repo.catalog(b)} == {source_a.source_id}
    assert len(repo.inspect("source")) == 2


def test_document_versions_reparse_and_old_positions_remain_readable(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    one = candidate("arxiv-v1", provider="arxiv", arxiv_id="2601.12345v1")
    two = candidate("arxiv-v2", provider="arxiv", arxiv_id="2601.12345v2")
    result = search(repo, task, (one, two))
    source1 = repo.add_source(task, one, result["search_id"])
    source2 = repo.add_source(task, two, result["search_id"])
    assert source1.source_id == source2.source_id
    # Already saved search identities are reusable, not extra search allowance.
    raw = b"%PDF-1.7\nversion-one\n%%EOF"
    payload = {"source_id": source1.source_id, "body_base64": base64.b64encode(raw).decode(), "sha256": hashlib.sha256(raw).hexdigest()}
    call = saved(repo, task, "fetch-v1", payload, kind="fetch", request={"source_id": source1.source_id, "url": one.pdf_url})
    original = repo.record_document(task, source1.source_id, raw, parsed(), call)
    reparse = repo.record_document(task, source1.source_id, raw, parsed(version="2"), call)
    assert original.document_id != reparse.document_id
    assert original.raw == reparse.raw
    assert repo.inspect("span", original.spans[1].span_id)["text"] == parsed().text[original.spans[1].start:original.spans[1].end]
    assert repo.read_span(task, original.spans[1].span_id)["text"] == repo.inspect("span", original.spans[1].span_id)["text"]
    assert repo.record_document(task, source1.source_id, raw, parsed(version="2"), call) == reparse
    assert len(repo.inspect("document")) == 2


def test_cache_rejects_changed_positions_or_uncertainty_for_identical_parser_identity(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    source, doc, raw, call = add_document(repo, task)
    changed = parsed().model_copy(update={"spans": (parsed().spans[0].model_copy(update={"uncertain": True}), *parsed().spans[1:])})
    with pytest.raises(FrameworkError) as failure:
        repo.record_document(task, source.source_id, raw, changed, call)
    assert failure.value.code == "identity_conflict"
    assert repo.inspect("document", doc.document_id)["spans"][0]["uncertain"] is False


def test_run_isolation_covers_task_source_search_span_response_and_binary(tmp_path):
    repo = setup_science(tmp_path)
    other = repo.workspace.create_run("literature_supported", "science")
    a, b = authorize(repo, "acquire"), authorize(other, "acquire")
    source, doc, _, operation = add_document(repo, a)
    with pytest.raises(FrameworkError): other.package(a)
    with pytest.raises(FrameworkError): other.inspect("source", source.source_id)
    with pytest.raises(FrameworkError): other.read_span(b, doc.spans[0].span_id)
    with pytest.raises(FrameworkError): other.binary.get(doc.raw)
    with pytest.raises(FrameworkError): ResourceLedger(other).row(operation)
    with pytest.raises(FrameworkError): other.add_source(b, candidate(), repo.searches(a)[0]["search_id"])
    assert other.inspect("source") == []
    assert other.science_reads(b.task_id) == ()


def test_location_is_not_reading_and_contextual_spans_enter_actual_reads(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    _, doc, _, _ = add_document(repo, task)
    assert repo.locate(task, "method")
    assert repo.selection_candidates(task)
    assert repo.science_reads(task.task_id) == ()
    delivered = repo.read_span(task, doc.spans[1].span_id)
    assert delivered["context"][0]["ref"]["span_id"] == doc.spans[2].span_id
    assert {r.span_id for r in repo.science_reads(task.task_id)} == {doc.spans[1].span_id, doc.spans[2].span_id}


def test_review_commits_covered_objects_and_leaves_only_the_missing_one(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    add_document(repo, task)
    finish(repo, task)
    extract(repo)
    reviewer = authorize(repo, "review")
    package = repo.package(reviewer)
    draft = ScienceDraft(kind="review", text="Unjustified blanket approval", reviews=tuple(
        ReviewItem(artifact_id=key, verdict="accepted", reason="claimed", span_ids=package.required_span_ids)
        for key in package.review_artifact_ids))
    with pytest.raises(FrameworkError, match="not actually delivered"):
        finish(repo, reviewer, draft, "unread")
    for span in package.required_span_ids: repo.read_span(reviewer, span)
    incomplete = draft.model_copy(update={"reviews": draft.reviews[:-1]})
    receipt, result = finish(repo, reviewer, incomplete, "incomplete")
    assert receipt.status == "partial"
    submitted = {item.artifact_id for item in incomplete.reviews}
    assert {row["artifact_id"] for row in repo.inspect("review")} == submitted
    assert [item.key for item in receipt.items if item.status == "rejected"] == [
        item.artifact_id for item in draft.reviews if item.artifact_id not in submitted]
    assert reviewer.task_id in repo.observe().blocked_task_ids
    assert repo.submit(reviewer, result) == receipt
    assert all(g["status"] == "open" for g in repo.inspect("gap"))


def test_author_cannot_rebind_role_or_submit_review_content(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    with pytest.raises(FrameworkError, match="changed|authorization|task|Task"):
        repo.package(task.model_copy(update={"role": "reviewer", "work_kind": "review"}))
    with pytest.raises(FrameworkError, match="Author/reviewer"):
        finish(repo, task, ScienceDraft(kind="review", text="Self-approval"))
    assert repo.inspect("review") == []
    assert repo.receipt(task.task_id) is None


def test_uncertain_ocr_is_never_adopted_as_accepted(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    add_document(repo, task, parse=parsed(uncertain=True))
    finish(repo, task)
    extract(repo)
    reviewer, draft = review(repo)
    # With no sound item left to commit the submission is rejected whole, and
    # nothing is ever adopted as accurate evidence.
    with pytest.raises(FrameworkError, match="Source review was not committed") as rejected:
        finish(repo, reviewer, draft, "attempt-approval")
    assert rejected.value.code == "uncertain_source"
    assert not repo.inspect("review")
    assert not repo.receipt(reviewer.task_id)
    assert not repo.observe().research[0]["accepted_relations"]


def test_insufficient_uncertain_review_is_recorded_with_its_gap(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    add_document(repo, task, parse=parsed(uncertain=True))
    finish(repo, task)
    extract(repo)
    reviewer, draft = review(repo, verdict="insufficient")
    finish(repo, reviewer, draft, "uncertain")
    assert {r["verdict"] for r in repo.inspect("review")} == {"insufficient"}
    assert not repo.observe().research[0]["accepted_relations"]


def test_failed_extraction_does_not_withdraw_unrelated_target_work(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    add_document(repo, task)
    finish(repo, task)
    extraction = authorize(repo, "extract")
    repo.report_failure(extraction.task_id, "unread_source",
        "Extraction cited a span that was not actually delivered")
    observed = repo.observe()
    menu = repo.legal_actions(observed)
    # The blocked extraction keeps the target alive: its own kind and the other
    # independently admitted work must stay visible instead of collapsing to stop.
    assert menu != [{"action": "stop"}]
    kinds = {item.get("work_kind") for item in menu if item["action"] == "dispatch"}
    assert kinds & {"extract", "acquire", "resolve_gap"}
    assert extraction.task_id in observed.blocked_task_ids


def test_two_acquisitions_for_one_gap_preserve_both_source_members(tmp_path):
    repo = setup_science(tmp_path)
    a, b = authorize(repo, "acquire"), authorize(repo, "acquire")
    barrier = threading.Barrier(2)

    def work(task, label):
        local = repo.workspace.run(repo.run_id)
        item = candidate(label, doi="10.1234/" + label)
        result = search(local, task, (item,))
        barrier.wait(timeout=10)
        return local.add_source(task, item, result["search_id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(work, a, "one"), pool.submit(work, b, "two")
        ids = {first.result().source_id, second.result().source_id}
    assert {s["source_id"] for s in repo.inspect("source")} == ids
    assert repo.observe().research[0]["sources_count"] == 2
    assert len(repo.inspect("gap")) == 1 and repo.inspect("gap")[0]["status"] == "open"


def test_empty_queries_and_new_response_ids_do_not_refresh_no_progress(tmp_path):
    repo = setup_science(tmp_path)
    # These two exact queries are explicitly granted before task snapshots are
    # created. New wording alone must still not count as scientific progress.
    with repo.workspace.transaction() as db:
        config = json.loads(repo._question(db, "method")["data"])
        config["query_terms"] = [f"method M condition C alternative wording {index}" for index in range(2)]
        db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id='method'", (json.dumps(config), repo.run_id))
    for index in range(2):
        task = authorize(repo, "acquire")
        search(repo, task, (), query=f"method M condition C alternative wording {index}")
        finish(repo, task)
        assert repo.observe().research[0]["no_progress"] == index + 1
    assert not any(a.get("work_kind") == "acquire" for a in repo.legal_actions(repo.observe()))
    assert len(repo.inspect("search")) == 2
    assert repo.inspect("gap")[0]["status"] == "open"


@pytest.mark.parametrize("shared_source", [True, False])
def test_related_document_update_stales_inflight_synthesis_but_unrelated_does_not(tmp_path, shared_source):
    repo = setup_science(tmp_path)
    add_question(repo)
    reviewed_evidence(repo)
    synth = authorize(repo, "synthesize")
    package = repo.package(synth)
    for span in package.required_span_ids: repo.read_span(synth, span)
    other = authorize(repo, "acquire", "other")
    # The second question can use the same work; a new document then affects both.
    item = candidate() if shared_source else candidate("unrelated", doi="10.1234/other")
    add_document(repo, other, item, label="changed-document", parse=parsed(finding="Condition C is contradicted."))
    draft = ScienceDraft(kind="synthesize", text="Summary based on the formerly approved evidence",
                         artifact_ids=package.artifact_ids, conclusion="supported", span_ids=package.required_span_ids)
    receipt, result = finish(repo, synth, draft)
    assert receipt.status == ("stale" if shared_source else "recorded")
    assert repo.submit(synth, result) == receipt
    assert len([a for a in repo.inspect("artifact") if a["kind"] == "anchor"]) == (0 if shared_source else 1)
    assert len(repo.inspect("review")) == 3  # original independent judgments are not rewritten


def test_new_reviewed_counterevidence_invalidates_an_older_question_view(tmp_path):
    repo = setup_science(tmp_path)
    reviewed_evidence(repo)
    synth = authorize(repo, "synthesize")
    old_package = repo.package(synth)
    for span in old_package.required_span_ids: repo.read_span(synth, span)
    original_reviews = repo.inspect("review")
    supplement = authorize(repo, "acquire")
    _, counter, _, _ = add_document(repo, supplement, candidate("counter", doi="10.1234/counter"),
        label="counter", parse=parsed(finding="Condition C fails; method M reduces the measured score."))
    finish(repo, supplement)
    extract(repo, document=counter, relation="contradicts")
    reviewer, assessment = review(repo)
    finish(repo, reviewer, assessment)
    assert repo.observe().research[0]["evidence_revision"] > old_package.evidence_revision
    assert repo.inspect("review")[:len(original_reviews)] == original_reviews
    draft = ScienceDraft(kind="synthesize", text="Old positive evidence only", conclusion="supported",
                         artifact_ids=old_package.artifact_ids, span_ids=old_package.required_span_ids)
    receipt, _ = finish(repo, synth, draft)
    assert receipt.status == "stale"
    relations = repo.observe().research[0]["accepted_relations"]
    assert {r["relation"] for r in relations} == {"supports", "contradicts"}
    assert repo.inspect("gap")[0]["status"] == "open"


def test_superseded_unreviewed_objects_do_not_poison_current_review_obligations(tmp_path):
    repo = setup_science(tmp_path)
    initial = authorize(repo, "acquire")
    add_document(repo, initial)
    finish(repo, initial)
    extract(repo)
    old_ids = set(repo.observe().research[0]["review_pending"])
    replacement = authorize(repo, "acquire")
    _, current, _, _ = add_document(repo, replacement, label="new-source-version")
    finish(repo, replacement)
    assert not old_ids.intersection(repo.observe().research[0]["review_pending"])
    extract(repo, document=current)
    reviewer, draft = review(repo)
    assert not old_ids.intersection(repo.package(reviewer).review_artifact_ids)
    finish(repo, reviewer, draft)


def test_relation_with_rejected_endpoint_never_enters_qualified_evidence(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    add_document(repo, task)
    finish(repo, task)
    extract(repo)
    reviewer, draft = review(repo)
    atom_ids = {a["artifact_id"] for a in repo.artifacts(reviewer) if a["kind"] == "atom"}
    mixed = draft.model_copy(update={"reviews": tuple(r.model_copy(update={"verdict": "rejected"})
        if r.artifact_id in atom_ids else r for r in draft.reviews)})
    finish(repo, reviewer, mixed)
    assert not repo.observe().research[0]["accepted_relations"]
    assert not any(a.get("work_kind") == "synthesize" for a in repo.legal_actions(repo.observe()))
    # Both independent judgments stay visible even when their combination is unusable.
    assert {r["verdict"] for r in repo.inspect("review")} == {"accepted", "rejected"}


def test_later_review_keeps_earlier_counterevidence_as_mandatory_reference(tmp_path):
    repo = setup_science(tmp_path)
    initial = authorize(repo, "acquire")
    _, negative, _, _ = add_document(repo, initial, candidate("negative"), label="negative",
        parse=parsed(finding="Condition C fails; method M reduces the measured score."))
    finish(repo, initial)
    extract(repo, relation="contradicts")
    reviewer, draft = review(repo)
    finish(repo, reviewer, draft)
    previously_reviewed = {r["artifact_id"] for r in repo.inspect("review")}
    supplement = authorize(repo, "acquire")
    supplement_context = ContextBuilder(repo).build(supplement)
    assert negative.spans[1].span_id in {s["ref"]["span_id"] for s in supplement_context["mandatory_spans"]}
    _, positive, _, _ = add_document(repo, supplement, candidate("positive"), label="positive")
    finish(repo, supplement)
    extract(repo, document=positive)
    next_review = authorize(repo, "review")
    package = repo.package(next_review)
    assert negative.spans[1].span_id in package.required_span_ids
    assert previously_reviewed.isdisjoint(package.review_artifact_ids)
    selected = {c.candidate_id: c for c in repo.selection_candidates(next_review)}
    assert selected[negative.spans[1].span_id].required


def test_replaying_an_old_document_commit_does_not_rewind_source_head(tmp_path):
    repo = setup_science(tmp_path)
    old_task = authorize(repo, "acquire")
    source, original, raw, call = add_document(repo, old_task, label="old-document")
    finish(repo, old_task)
    fresh = authorize(repo, "acquire")
    _, new, _, _ = add_document(repo, fresh, label="new-document", parse=parsed(finding="New counterevidence."))
    before = repo.observe().research[0]["unextracted_document_ids"]
    assert new.document_id in before and original.document_id not in before
    assert repo.record_document(old_task, source.source_id, raw, parsed(), call) == original
    assert repo.observe().research[0]["unextracted_document_ids"] == before


def test_structural_context_is_one_hop_and_tail_counterevidence_remains_readable(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    parts = ["Method M requires condition C.", "Local explanation of the applicability condition.",
             "Other experimental setup details.", "Unrelated appendix entry.",
             "TAIL_COUNTEREVIDENCE: method M fails under distribution shift."]
    text, start, spans = "\n\n".join(parts), 0, []
    for index, part in enumerate(parts):
        spans.append(ParsedSpan(key=f"p{index}", page=index + 1, start=start, end=start + len(part),
            context_keys=(f"p{index + 1}",) if index < 4 else (), origin="fixture"))
        start += len(part) + 2
    document = ParsedDocument(parser=parsed().parser, text=text, structure={"fixture": "neighbor-chain"}, spans=tuple(spans))
    _, doc, _, _ = add_document(repo, task, parse=document)
    delivered = repo.read_span(task, doc.spans[0].span_id)
    assert {r.span_id for r in repo.science_reads(task.task_id)} == {doc.spans[0].span_id, doc.spans[1].span_id}
    assert [s["ref"]["span_id"] for s in delivered["context"]] == [doc.spans[1].span_id]
    located = repo.locate(task, "TAIL_COUNTEREVIDENCE")
    assert located[0]["span_id"] == doc.spans[4].span_id
    assert "fails under distribution shift" in repo.read_span(task, doc.spans[4].span_id)["text"]
    assert not {doc.spans[2].span_id, doc.spans[3].span_id}.intersection(r.span_id for r in repo.science_reads(task.task_id))
    finish(repo, task)
    author = authorize(repo, "extract")
    repo.read_span(author, doc.spans[0].span_id)
    draft = ScienceDraft(kind="extract", text="A local applicability atom; no claim to full-document coverage",
        atoms=(AtomDraft(key="a", mechanism=parts[0], conditions=("condition C",), effect="sets applicability",
                         span_ids=(doc.spans[0].span_id,)),),
        statements=(StatementDraft(key="s", statement=parts[0], conditions=("condition C",), span_ids=(doc.spans[0].span_id,)),),
        relations=(RelationDraft(key="r", atom_key="a", statement_key="s", relation="bounds", reason="States a condition"),))
    finish(repo, author, draft)
    reviewer = authorize(repo, "review")
    assert set(repo.package(reviewer).required_span_ids) == {doc.spans[0].span_id, doc.spans[1].span_id}


def test_short_draft_keys_do_not_break_cross_question_faithfulness_reuse(tmp_path):
    repo = setup_science(tmp_path)
    add_question(repo)
    author, _, _, original_doc = reviewed_evidence(repo)
    original_artifacts = repo.inspect("artifact")
    original_ids = {a["kind"]: a["artifact_id"] for a in original_artifacts}
    original_reviews = repo.inspect("review")
    original_draft = ScienceDraft.model_validate(repo.blobs.get(repo.receipt(author.task_id).content))

    acquire = authorize(repo, "acquire", "other")
    _, second_doc, _, _ = add_document(repo, acquire)
    assert second_doc.document_id == original_doc.document_id
    finish(repo, acquire)
    second_author = authorize(repo, "extract", "other")
    for span in second_doc.spans:
        repo.read_span(second_author, span.span_id)
    draft = original_draft.model_copy(update={
        "atoms": tuple(a.model_copy(update={"key": "second_atom"}) for a in original_draft.atoms),
        "statements": tuple(s.model_copy(update={"key": "second_statement"}) for s in original_draft.statements),
        "relations": tuple(r.model_copy(update={"key": "second_relation", "atom_key": "second_atom",
                                                  "statement_key": "second_statement"}) for r in original_draft.relations),
    })
    receipt, _ = finish(repo, second_author, draft)
    # Temporary labels remain in the saved author output, never scientific identity.
    assert repo.blobs.get(receipt.content)["atoms"][0]["key"] == "second_atom"
    artifacts = repo.inspect("artifact")
    assert {a["artifact_id"] for a in artifacts if a["kind"] == "atom"} == {original_ids["atom"]}
    assert {a["artifact_id"] for a in artifacts if a["kind"] == "statement"} == {original_ids["statement"]}
    relations = [a for a in artifacts if a["kind"] == "relation"]
    assert len(relations) == 2
    second_relation = next(a for a in relations if a["data"]["target_id"] == "other")
    assert second_relation["artifact_id"] != original_ids["relation"]
    assert second_relation["data"]["atom_id"] == original_ids["atom"]
    assert second_relation["data"]["statement_id"] == original_ids["statement"]
    assert repo.inspect("review") == original_reviews

    reviewer = authorize(repo, "review", "other")
    package = repo.package(reviewer)
    assert package.review_artifact_ids == (second_relation["artifact_id"],)
    references = {a["artifact_id"]: a for a in repo.artifacts(reviewer)}
    assert references[original_ids["atom"]]["review_status"] == "accepted"
    assert references[original_ids["statement"]]["review_status"] == "accepted"
    assert references[second_relation["artifact_id"]]["review_status"] == "not_reviewed"
    assert not next(v for v in repo.observe().research if v["target_id"] == "other")["accepted_relations"]
    for span in package.required_span_ids:
        repo.read_span(reviewer, span)
    review_draft = ScienceDraft(kind="review", text="Assess only the new question-bound relationship",
        reviews=(ReviewItem(artifact_id=second_relation["artifact_id"], verdict="accepted",
                            reason="This relation applies to the independently assigned second question",
                            span_ids=package.required_span_ids),))
    finish(repo, reviewer, review_draft)
    assert len(repo.inspect("review")) == len(original_reviews) + 1
    assert len(next(v for v in repo.observe().research if v["target_id"] == "other")["accepted_relations"]) == 1


def test_supplement_package_preserves_original_negative_review_and_affected_objects(tmp_path):
    repo = setup_science(tmp_path)
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire)
    finish(repo, acquire)
    extract(repo)
    reviewer, draft = review(repo)
    kinds = {artifact["artifact_id"]: artifact["kind"] for artifact in repo.artifacts(reviewer)}
    opinions = {
        "atom": ("insufficient", "The mechanism omits how condition C is established.\n"
                 "Locate the original measurement and its calibration procedure; retain the stated limitation."),
        "statement": ("rejected", "The reported effect does not establish the claimed applicability.\n"
                      "The source reports only one setting. Obtain evidence under the missing control condition."),
    }
    judgments = []
    for item in draft.reviews:
        if kinds[item.artifact_id] in opinions:
            verdict, reason = opinions[kinds[item.artifact_id]]
            item = item.model_copy(update={"verdict": verdict, "reason": reason})
        judgments.append(item)
    assessment = draft.model_copy(update={"reviews": tuple(judgments)})
    receipt, result = finish(repo, reviewer, assessment)
    original_reviews = repo.inspect("review")
    negative = [record for record in original_reviews if record["verdict"] in {"rejected", "insufficient"}]
    assert len(negative) == 2
    # Recovery must not create another gap or rewrite the original criticism.
    gaps = repo.inspect("gap")
    assert repo.submit(reviewer, result) == receipt
    assert repo.inspect("gap") == gaps
    assert repo.inspect("review") == original_reviews
    supplement = authorize(repo, "acquire")
    package = repo.package(supplement)
    for record in negative:
        linked = [gap for gap in package.gaps if record["review_id"] in gap.original_review_ids]
        assert linked, "A supplementation task lost the original independent review"
        assert any(record["artifact_id"] in gap.affected_ids for gap in linked)
        assert record["artifact_id"] in package.artifact_ids
        assert any(record["reason"] in gap.description + "\n" + gap.needed_fact for gap in linked)
        assert all(gap.status == "open" for gap in linked)
    context = ContextBuilder(repo).build(supplement)
    visible = json.dumps(context, ensure_ascii=False)
    assert all(record["review_id"] in visible and json.dumps(record["reason"])[1:-1] in visible for record in negative)
