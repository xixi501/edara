"""Offline scientific engineering fixtures; never provider or benchmark answers.

Profiles configure visible documents and explicit transports. The model receives
their actual text and tool results, never this profile name.
"""
from __future__ import annotations

from ..domain.contracts import FrameworkError

SCIENCE_PROFILES = (
    "literature_supported", "literature_contradicted", "literature_empty",
    "literature_fetch_failure", "literature_insufficient", "literature_jev",
    "literature_summary", "literature_local",
)
QUESTION = "Does method M meet condition C and merit subsequent experiment design?"
QUERY = "method M condition C"


def profile(name: str) -> dict:
    if name.startswith("study_"):
        from .study import profile as study_profile
        return study_profile(name)
    if name.startswith("proposal_"):
        from .proposal import profile as proposal_profile
        return proposal_profile(name)
    if name not in SCIENCE_PROFILES:
        raise FrameworkError("invalid_profile", "Unknown offline literature profile")
    mechanism = "Method M uses adaptive selection. Applicability requires condition C."
    finding = ("The experiment satisfies condition C. Under condition C, method M improves "
               "the measured score from 0.50 to 0.70.")
    if name == "literature_contradicted":
        finding = ("The experiment violates condition C. Method M does not improve the "
                   "measured score; the reported score decreases from 0.50 to 0.40.")
    elif name == "literature_insufficient":
        finding = ("Measurements omit condition C. The report is insufficient to determine "
                   "whether the applicability condition holds.")
    limitation = "Limitations: only the reported synthetic setting was measured; generalization is untested."
    text = "\n\n".join((mechanism, finding, limitation))
    raw = b"%PDF-1.7\nOffline fixture only; real Docling acceptance uses generated PDFs.\n%%EOF"
    url = "https://fixtures.invalid/method-m.pdf"
    items = [{"DOI": "10.1234/method-m", "title": ["Measured applicability of method M"],
              "abstract": "A synthetic report of method M under condition C.",
              "link": [{"URL": url, "content-type": "application/pdf"}]}]
    if name == "literature_empty":
        items = []
    document = ({"status": "fetch_failed", "error": "Fixture access is unavailable"}
                if name == "literature_fetch_failure" else raw)
    result = {
        "goal": "Build an independently reviewed, source-grounded answer to the research question.",
        "question": QUESTION, "conditions": ["Applicability requires condition C."],
        "query_terms": [QUERY], "providers": ["crossref"],
        "selector": "jev" if name == "literature_jev" else "lexical",
        # This fake capacity is a conservative UTF-8 byte/framing allowance;
        # full reviewer schemas, evidence and preserved tool receipts all count.
        "input_token_limit": 64000, "output_token_limit": 2000,
        "summary_trigger": 4 if name == "literature_summary" else 12,
        "summary_keep": 2 if name == "literature_summary" else 4,
        "fixtures": {
            "searches": {("crossref", QUERY): {"status": "ok", "message": {"items": items}}},
            "documents": {url: document}, "parsed_documents": {raw: text},
        },
    }
    if name == "literature_local":
        result.update(providers=["local"], query_terms=["local PDF"], input_token_limit=64000)
    return result


def service(repo, calls):
    """Use the frozen run transport; never fall back from live to fixtures."""
    from ..literature import LiteratureService, FixtureParser, FixtureTransport
    from ..providers.decisions import Selector, FixtureDecisionsTransport
    live = repo.live_config() if hasattr(repo, "live_config") else None
    if live is not None:
        from ..literature.parser import DoclingParser
        from ..providers.live_literature import LiveLiteratureTransport
        configured = repo.runtime_settings()
        if configured.get("selector") != "lexical" or not isinstance(configured.get("parser"), dict):
            raise FrameworkError("live_not_ready", "Live literature needs explicit Docling resources and its approved lexical selector")
        return LiteratureService(repo, calls, LiveLiteratureTransport(live.retrieval),
            DoclingParser(**configured["parser"], workspace=repo.root, workspace_lock=repo.workspace.root),
            selector=Selector("lexical", calls))
    if getattr(getattr(repo, "workspace", None), "identity", {}).get("mode") == "live":
        raise FrameworkError("live_not_ready", "Live workspace has no frozen literature configuration")
    settings = profile(repo.profile_name())
    if repo.profile_name() == "literature_local":
        from ..domain.science import BinaryBlob
        from ..literature.parser import DoclingParser
        from ..providers.literature import LocalImportTransport
        configured = repo.runtime_settings().get("local_input")
        if not configured:
            raise FrameworkError("missing_local_input", "Local PDF and explicit parser configuration are required")
        raw = repo.binary.get(BinaryBlob.model_validate(configured["raw"]))
        return LiteratureService(repo, calls,
            LocalImportTransport.from_bytes(raw, configured["title"]),
            DoclingParser(**configured["parser"], workspace=repo.root, workspace_lock=repo.workspace.root),
            selector=Selector("lexical", calls))
    fixtures = settings["fixtures"]
    return LiteratureService(repo, calls,
        FixtureTransport(fixtures["searches"], fixtures["documents"]),
        FixtureParser(fixtures["parsed_documents"]),
        selector=Selector(settings["selector"], calls, FixtureDecisionsTransport()))
