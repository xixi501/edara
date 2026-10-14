"""One query grant interpretation for tools, transports and stored source facts."""
from __future__ import annotations

from ..domain.contracts import FrameworkError


def authorize_query(package, provider, query):
    """Check authorization, not scientific relevance by word overlap.

    A goal grant delegates query reformulation to the worker within its saved
    target/question/gaps. Policy and independent review assess resulting evidence.
    It never grants another target, provider, or larger request allowance.
    """
    if provider not in package.allowed_providers:
        raise FrameworkError("scope_violation", "Search provider is outside the task grant")
    if (not isinstance(query, str) or not query.strip() or len(query) > package.max_query_chars
            or any(ord(character) < 32 and character not in "\t\n\r" for character in query)):
        raise FrameworkError("scope_violation", "Search query must be nonempty, bounded text")
    if package.query_scope == "exact":
        if query not in package.query_terms:
            raise FrameworkError("scope_violation", "Search query differs from the exact task grant")
    elif package.query_scope == "goal":
        if (not package.target_id or not package.task_id or not package.run_id or not package.question.strip()
                or any(gap.target_id != package.target_id for gap in package.gaps)):
            raise FrameworkError("scope_violation", "Query reformulation requires one explicit authorized research target")
    else:
        raise FrameworkError("scope_violation", "Unknown query authorization contract")
