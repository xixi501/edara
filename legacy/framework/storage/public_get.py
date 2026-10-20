"""Confirmed local connection closure is distinct from an unknown GET result."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit, urljoin

from ..domain.contracts import FrameworkError
from ..domain.workspace import Quote, ScopedBlob
from ..providers.live_literature import _public_url, search_url
from .blobs import canonical
from .workspace import dump

SQL = """
CREATE TABLE IF NOT EXISTS public_get_keys(
 operation_id TEXT REFERENCES operations, fingerprint TEXT NOT NULL,
 PRIMARY KEY(operation_id,fingerprint));
CREATE INDEX IF NOT EXISTS public_get_fingerprints ON public_get_keys(fingerprint);
CREATE TABLE IF NOT EXISTS public_get_releases(
 operation_id TEXT PRIMARY KEY REFERENCES operations, run_id TEXT NOT NULL,
 request_ref TEXT NOT NULL, evidence_ref TEXT NOT NULL, data TEXT NOT NULL);
"""
RULE = "closed-free-public-get/v1"


def _hash(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _url_key(url):
    value = urlsplit(url)
    if value.scheme != "https" or value.username or value.password or value.fragment or value.port not in {None, 443}:
        raise FrameworkError("unauthorized", "A public GET needs its credential-free HTTPS URL")
    return _hash(["GET", urlunsplit(("https", value.hostname.casefold(), value.path, value.query, ""))])


def identity(kind, request, config):
    body = request.get("request", {})
    if request.get("provider_mode") != "live" or kind not in {"search", "fetch"}:
        raise FrameworkError("unauthorized", "Only explicit live literature GET requests qualify")
    if kind == "search":
        provider, query = body.get("provider"), body.get("query")
        url = search_url(config.retrieval, provider, query)
        # Changing task IDs, case, whitespace or result count cannot retry an
        # unresolved logical query. This is not a semantic similarity claim.
        keys = {_hash(["search", provider, " ".join(query.casefold().split())])}
    else:
        url = _public_url(body.get("url"), {host.casefold().rstrip(".") for host in config.retrieval.allowed_pdf_hosts})
        keys = set()
    keys.add(_url_key(url))
    return url, keys


def check(db, operation_id, keys=None):
    keys = keys if keys is not None else {row[0] for row in db.execute(
        "SELECT fingerprint FROM public_get_keys WHERE operation_id=?", (operation_id,))}
    for key in keys:
        if db.execute("SELECT 1 FROM public_get_keys k JOIN operations o USING(operation_id) "
            "WHERE k.fingerprint=? AND o.phase='outcome_unknown' AND o.operation_id!=? LIMIT 1",
            (key, operation_id)).fetchone():
            raise FrameworkError("prior_unknown_request", "This public request already has an unresolved outcome; choose a different query or source")


def register(db, operation_id, kind, request, config):
    _, keys = identity(kind, request, config)
    check(db, operation_id, keys)
    db.executemany("INSERT OR IGNORE INTO public_get_keys VALUES (?,?)", [(operation_id, key) for key in keys])


def prepare_release(repo, operation_id, proof, *, operator=None):
    with repo.workspace.connection() as db:
        row = dict(repo._operation(db, operation_id))
        config = repo.live_config()
        info = dict(repo._info(db))
    quote = Quote.model_validate_json(row["quote"])
    expected_account = "literature:pdf" if row["kind"] == "fetch" else None
    request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
    if row["kind"] == "search":
        expected_account = "literature:" + str(request.get("request", {}).get("provider"))
    if (repo.workspace.identity["mode"] != "live" or config is None or row["kind"] not in {"search", "fetch"}
            or quote.mode != "live" or quote.pricing_version != "public-literature-zero-v1"
            or quote.cost_bound_microusd != 0 or row["hold"] != 0 or row["cost"] is not None
            or row["account_id"] != expected_account or row["response_ref"]
            or row["phase"] not in {"dispatching", "outcome_unknown"}):
        raise FrameworkError("unauthorized", "This exception cannot release a paid, model, job or unbound operation")
    if operator is None and not config.retrieval.release_closed_public_get_slots:
        return None
    if operator is not None and (not isinstance(operator, dict) or not isinstance(operator.get("authorization"), str)
            or not operator["authorization"].strip() or not re.fullmatch(r"[a-f0-9]{64}", str(operator.get("evidence_sha256", "")))
            or not (info["paused"] or info["stopped"])):
        raise FrameworkError("unauthorized", "Historical reconciliation requires explicit operator evidence and a stopped or paused run")
    original_url, keys = identity(row["kind"], request, config)
    if (not isinstance(proof, dict) or proof.get("rule") != RULE or proof.get("method") != "GET"
            or proof.get("local_transport_closed") is not True or proof.get("authenticated") is not False):
        raise FrameworkError("unconfirmed_closure", "An unknown result alone does not prove a public connection closed")
    urls = proof.get("urls")
    if not isinstance(urls, list) or not urls or urls[0] != original_url or len(urls) > 6:
        raise FrameworkError("unbound_response", "Closure evidence must bind the original request and actual redirect route")
    if row["kind"] == "search" and urls != [original_url]:
        raise FrameworkError("unbound_response", "Search does not follow redirects")
    exchanges = proof.get("completed_exchanges", [])
    if not isinstance(exchanges, list) or len(exchanges) != len(urls) - 1:
        raise FrameworkError("unbound_response", "Every completed redirect needs its original HTTP fact")
    for index, exchange in enumerate(exchanges):
        request_fact = exchange.get("request", {}) if isinstance(exchange, dict) else {}
        headers = exchange.get("headers", {}) if isinstance(exchange, dict) else {}
        if (not isinstance(request_fact, dict) or not isinstance(headers, dict)
                or request_fact.get("method") != "GET" or request_fact.get("url") != urls[index]
                or exchange.get("status_code") not in {301, 302, 303, 307, 308}
                or not isinstance(headers.get("location"), str)
                or urljoin(urls[index], headers["location"]) != urls[index + 1]):
            raise FrameworkError("unbound_response", "Closure route differs from its saved redirect chain")
    for url in urls:
        if row["kind"] == "fetch":
            _public_url(url, {host.casefold().rstrip(".") for host in config.retrieval.allowed_pdf_hosts})
        keys.add(_url_key(url))
    evidence = {"proof": proof, "operator": operator, "request_ref": row["request_ref"]}
    ref = repo.blobs.put(evidence)
    return {"rule": RULE, "operation_id": operation_id, "run_id": repo.run_id,
        "account_id": row["account_id"], "request_ref": row["request_ref"], "send_count": row["send_count"],
        "evidence_ref": dump(ref), "fingerprints": sorted(keys), "recorded_at": repo.workspace.clock(),
        "outcome": "outcome_unknown", "released_resource": "account_slot_only"}


def commit_release(db, row, fact):
    if fact is None:
        return None
    old = db.execute("SELECT data FROM public_get_releases WHERE operation_id=?", (row["operation_id"],)).fetchone()
    if old:
        saved = json.loads(old[0])
        if saved["request_ref"] != fact["request_ref"] or saved["evidence_ref"] != fact["evidence_ref"]:
            raise FrameworkError("identity_conflict", "The original closure receipt cannot be replaced")
        return saved
    if (not db.in_transaction or row["phase"] != "outcome_unknown" or row["response_ref"]
            or row["hold"] != 0 or row["cost"] is not None
            or any(row[key] != fact[key] for key in ("operation_id", "run_id", "account_id", "request_ref", "send_count"))):
        raise FrameworkError("identity_conflict", "Operation binding changed before public-slot reconciliation")
    db.executemany("INSERT OR IGNORE INTO public_get_keys VALUES (?,?)",
        [(row["operation_id"], key) for key in fact["fingerprints"]])
    db.execute("INSERT INTO public_get_releases VALUES (?,?,?,?,?)", (row["operation_id"], row["run_id"],
        row["request_ref"], fact["evidence_ref"], dump(fact)))
    db.execute("UPDATE operations SET slot_active=0 WHERE operation_id=?", (row["operation_id"],))
    return fact


def receipt(repo, operation_id):
    with repo.workspace.connection() as db:
        row = db.execute("SELECT data FROM public_get_releases WHERE run_id=? AND operation_id=?",
            (repo.run_id, operation_id)).fetchone()
        return json.loads(row[0]) if row else None


def reconcile_stopped(repo, operation_id, proof, operator):
    """Operator-only entry; no worker tool exposes this action."""
    from ..runtime.ownership import own_run
    with own_run(repo.root):
        fact = prepare_release(repo, operation_id, proof, operator=operator)
        with repo.workspace.transaction() as db:
            return commit_release(db, repo._operation(db, operation_id), fact)
