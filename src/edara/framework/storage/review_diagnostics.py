"""Exact source-review submission defects; never rewrite a model's judgments."""
import hashlib
import json

from ..domain.contracts import FrameworkError
from ..domain.science import SourceReviewDiagnostic
from ..domain.workspace import ScopedBlob
from .run_repository import dump


def require_request_package(repo, db, task, package, response_row):
    """An opaque review cannot declare its scope; verify the actual task input."""
    from ..context.builder import context_package, restore_dependencies
    expected_package = context_package(task, package).model_dump(mode="json")
    request = repo.blobs.get(ScopedBlob.model_validate_json(response_row["request_ref"]))
    def contexts(messages):
        result = []
        for message in messages:
            data = message.get("data", {})
            content = (data.get("content") if message.get("type") == "human" else
                message.get("content") if message.get("role") == "user" else None)
            if not isinstance(content, str):
                continue
            try:
                value = json.loads(content)
            except ValueError:
                continue
            if isinstance(value, dict) and value.get("kind") == "task_package":
                result.append(restore_dependencies(value))
        return result
    packets = contexts(request.get("messages", ()))
    wire = request.get("prepared_call", {}).get("body", {}).get("messages")
    if wire is not None:
        packets.extend(contexts(wire))
    expected_count = 2 if wire is not None else 1
    if len(packets) != expected_count or any(value.get("package") != expected_package for value in packets):
        raise FrameworkError("unbound_package", "Original source-review request differs from its frozen package")
    for packet in packets:
        records = {a["artifact_id"]: a for a in packet.get("artifacts", ())}
        for identity in package.review_artifact_ids:
            row = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?", (repo.run_id,identity)).fetchone()
            original = json.loads(row[0]) if row else {}
            supplied = records.get(identity, {})
            if not original or any(supplied.get(key) != value for key,value in original.items()):
                raise FrameworkError("unread_artifact", "Original review object was not delivered unchanged")


def require_request_sources(repo, package, response_row):
    """The saved request must contain literal source bodies, not just read IDs."""
    request = repo.blobs.get(ScopedBlob.model_validate_json(response_row["request_ref"]))
    found = set()

    def source_body(value):
        if not isinstance(value, dict):
            return
        ref, body = value.get("ref"), value.get("text")
        if isinstance(ref, dict) and isinstance(body, str):
            actual = hashlib.sha256(body.encode()).hexdigest()
            if ref.get("run_id") == repo.run_id and ref.get("text_sha256") == actual:
                found.add((ref.get("span_id"), actual))
        neighbors = value.get("context", ())
        for neighbor in neighbors if isinstance(neighbors, (tuple, list)) else ():
            source_body(neighbor)

    def memory_receipts(value):
        if (not isinstance(value, dict) or set(value) != {"kind", "notes", "tool_results"}
                or value.get("kind") != "working_memory" or not isinstance(value["tool_results"], list)):
            return
        for receipt in value["tool_results"]:
            if (isinstance(receipt, dict) and receipt.get("name") == "read_span"
                    and receipt.get("status") == "success" and receipt.get("tool_call_id")):
                source_body(receipt.get("content"))

    def scan(value):
        if isinstance(value, dict):
            data = value.get("data")
            content = data.get("content") if value.get("type") == "human" and isinstance(data, dict) else value.get("content") if value.get("role") == "user" else None
            if isinstance(content, str) and content.startswith("Here is a summary of the conversation to date:\n\n"):
                try:
                    memory_receipts(json.loads(content.removeprefix("Here is a summary of the conversation to date:\n\n")))
                except ValueError:
                    pass
                return
            if value.get("kind") == "working_memory":
                return  # Only the controlled human/user summary envelope supplies receipts.
            if value.get("kind") == "working_summary":
                return
            ref, body = value.get("ref"), value.get("text")
            if isinstance(ref, dict) and isinstance(body, str):
                actual = hashlib.sha256(body.encode()).hexdigest()
                if ref.get("run_id") == repo.run_id and ref.get("text_sha256") == actual:
                    found.add((ref.get("span_id"), actual))
            for child in value.values():
                scan(child)
        elif isinstance(value, list):
            for child in value:
                scan(child)
        elif isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except ValueError:
                return
            if not isinstance(parsed, str):
                scan(parsed)

    scan(request.get("messages", ()))
    # The provider-facing prepared body is separately checked when present.
    prepared = request.get("prepared_call")
    body = prepared.get("body") if isinstance(prepared, dict) else None
    transport = body.get("messages") if isinstance(body, dict) else None
    if repo.workspace.identity["mode"] == "live" and (not isinstance(transport, list) or not transport):
        raise FrameworkError("unread_source", "The bound live request lacks its actual wire messages")
    model_sources = found.copy()
    if transport is not None:
        found.clear()
        scan(transport)
        model_sources.intersection_update(found)
    with repo.workspace.connection() as connection:
        required = {(span.span_id, span.text_sha256) for document in repo._documents(connection, repo._task(connection, package.task_id))
                    for span in document.spans if span.span_id in package.required_span_ids}
    if {key for key, _ in required} != set(package.required_span_ids) or not required <= model_sources:
        raise FrameworkError("unread_source", "The bound final request lacks required immutable original text")


def diagnose(repo, db, task, package, draft):
    expected = set(package.review_artifact_ids)
    declared = [item.artifact_id for item in draft.reviews]
    if not set(declared) <= set(package.artifact_ids):
        raise FrameworkError("review_scope", "Review declares unauthorized objects")
    reads = {r.span_id for r in repo._science_reads(db, task.task_id)}
    if not set(package.required_span_ids) <= reads:
        raise FrameworkError("unread_source", "Required source context was not actually delivered")
    spans = {s.span_id: s for d in repo._documents(db, task) for s in d.spans}
    result = [SourceReviewDiagnostic(artifact_id=item.artifact_id, path=f"reviews.{index}.artifact_id",
        code="review_coverage", error_type="not_assigned", declared_span_ids=item.span_ids)
        for index,item in enumerate(draft.reviews) if item.artifact_id not in expected]
    result.extend(SourceReviewDiagnostic(artifact_id=key, path="reviews", code="review_coverage",
        required_span_ids=tuple(sorted(repo._artifact_spans(db, key))),
        delivered_span_ids=tuple(sorted(repo._artifact_spans(db, key) & reads)))
        for key in sorted(expected - set(declared)))
    for key in sorted(set(declared) & expected):
        positions = tuple(index for index, value in enumerate(declared) if value == key)
        if len(positions) > 1:
            result.append(SourceReviewDiagnostic(artifact_id=key,
                path=f"reviews.{positions[1]}.artifact_id", code="review_coverage",
                required_span_ids=tuple(sorted(repo._artifact_spans(db, key))),
                delivered_span_ids=tuple(sorted(repo._artifact_spans(db, key) & reads)),
                duplicate_indices=positions))
    for index, item in enumerate(draft.reviews):
        if item.artifact_id not in expected:
            if not set(item.span_ids) <= reads:
                raise FrameworkError("unread_source", "An unassigned judgment also declares undelivered sources")
            continue  # Diagnose the extra entry; never review or adopt it.
        required = repo._artifact_spans(db, item.artifact_id)
        cited = set(item.span_ids)
        if not required <= reads or not cited <= reads or not required <= spans.keys():
            raise FrameworkError("unread_source", "Review requires unavailable or undelivered original sources: " + item.artifact_id)
        missing = required - cited
        uncertain = {key for key in required if spans[key].uncertain} if item.verdict == "accepted" else set()
        for code, path in (("review_source_declaration", "span_ids"), ("uncertain_source", "verdict")):
            if not (missing if code == "review_source_declaration" else uncertain):
                continue
            result.append(SourceReviewDiagnostic(artifact_id=item.artifact_id,
                path=f"reviews.{index}.{path}", code=code, required_span_ids=tuple(sorted(required)),
                declared_span_ids=tuple(sorted(cited)), delivered_span_ids=tuple(sorted(required & reads)),
                missing_span_ids=tuple(sorted(missing)), uncertain_span_ids=tuple(sorted(uncertain))))
    return tuple(result)


def require_valid(repo, db, task, package, draft):
    defects = diagnose(repo, db, task, package, draft)
    if defects:
        raise FrameworkError(defects[0].code, "Source review was not committed: " +
            dump([item.model_dump(mode="json") for item in defects]))
