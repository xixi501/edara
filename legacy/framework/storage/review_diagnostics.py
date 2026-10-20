"""Exact source-review submission defects; never rewrite a model's judgments."""
import json

from ..domain.contracts import FrameworkError
from ..domain.science import SourceReviewDiagnostic
from .run_repository import dump


def require_request_package(repo, db, task, package, response_row):
    """An opaque review cannot declare its scope; verify actual worker inputs."""
    from .worker_delivery import delivery_for_response, require_package
    delivery = delivery_for_response(repo, db, task, response_row)
    require_package(delivery, task, package)
    for identity in package.review_artifact_ids:
        row = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?",
                         (repo.run_id, identity)).fetchone()
        original = json.loads(row[0]) if row else {}
        if not original or not any(all(supplied.get(key) == value for key, value in original.items())
                                   for supplied in delivery.artifacts.get(identity, ())):
            raise FrameworkError("unread_artifact", "Original review object was not delivered unchanged to a scientific worker")


def require_request_sources(repo, package, response_row):
    """Actual received worker requests, never summary or repair inputs, prove reads."""
    from .worker_delivery import delivery_for_response, require_sources
    with repo.workspace.connection() as db:
        task = repo._task(db, package.task_id)
        delivery = delivery_for_response(repo, db, task, response_row)
        required = [span for document in repo._documents(db, task) for span in document.spans
                    if span.span_id in package.required_span_ids]
        if {span.span_id for span in required} != set(package.required_span_ids):
            raise FrameworkError("unread_source", "Required sources lost their exact authorized document version")
        require_sources(delivery, required, code="unread_source")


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
