"""Pinned KDD IdeaBench intake. Target material never enters public cases."""
from __future__ import annotations

import ast
import csv
import hashlib
import json
import re
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest
from ..policy.bootstrap import _publish_request
from ..scout.boundary import VERSION as BOUNDARY_VERSION, identity_hashes, validate as validate_boundary

REVISION = "9dbd125f2e72987a852a26afa3abd018bf518049"
SCHEMA = "edara.ideabench-kdd-case/v1"
BATCH_SCHEMA = "edara.ideabench-kdd-batch/v1"
SEED = 20261103
BLOBS = {"target_papers.csv": "6551caf6d161bae239400ba126a96ba37c2ecb1a",
         "filtered_references.csv": "b8cc0213399b5e2acae2072ee2b1de7174a2b5be",
         "ideabench_clustering.json": "6bb285d0aa12406fcf50b48fc15695f71b214a13"}
PUBLIC_FIELDS = {"schema_version", "case_id", "split", "setting", "topic", "references", "source_boundary"}
REFERENCE_FIELDS = {"reference_id", "title", "abstract", "year", "externalIds"}
OUTPUT_REQUIREMENT = ("The final reviewed Plan.hypothesis must be a self-contained concise English paragraph "
                      "describing the proposed mechanism and a testable prediction. Report a prospective design, "
                      "not unperformed experimental results. The supplied seed documents contain abstracts only.")
CONCISE_OUTPUT_VERSION = 'concise-hypothesis/v1'
CONCISE_OUTPUT_REQUIREMENT = (
    'Write one self-contained English paragraph, preferably 80-150 words, describing the core mechanism '
    'and main testable prediction. Retain conditions necessary to understand the claim. Detailed statistical '
    'and operational protocols belong in the full design rather than the hypothesis. This length is guidance, '
    'not a scientific rejection threshold. Describe prospective research, not unperformed results.')


def publish(path, value):
    _publish_request(Path(path), value)


def _object(raw):
    if not raw:
        return {}
    value = ast.literal_eval(raw) if isinstance(raw, str) else raw
    if not isinstance(value, dict):
        raise FrameworkError("benchmark_source_invalid", "Expected bibliographic identity mapping")
    return {str(k): str(v) for k, v in value.items() if v is not None}


def case_identity(target_id, seed=SEED):
    return "ib-" + digest([REVISION, seed, target_id])[:24]


def reference_text(reference):
    return "# " + reference["title"] + "\n\n## Abstract (provided excerpt; full text not supplied)\n\n" + reference["abstract"] + "\n"


def topic_text(references):
    # The TopicBrief topic is bounded to 500 characters. Source abstracts belong
    # in the frozen planning context, not in the short topic identifier.
    return ("Propose a novel research hypothesis grounded in the three supplied background abstracts, "
            "using their insights rather than copying their ideas. " + OUTPUT_REQUIREMENT)


def public_reference(row):
    return {"reference_id": row["paperId"], "title": row["title"].strip(),
            "abstract": row["abstract"].strip(), "year": row.get("year", ""),
            "externalIds": _object(row.get("externalIds"))}


def sample_references(target_id, references, seed=SEED):
    unique = {}
    for row in references:
        if row.get("title", "").strip() and row.get("abstract", "").strip() not in {"", "nan"}:
            ref = public_reference(row)
            previous = unique.setdefault(ref["reference_id"], ref)
            if previous != ref:
                raise FrameworkError("benchmark_source_invalid", "Conflicting duplicate reference")
    return sorted(unique.values(), key=lambda r: digest([seed, target_id, r["reference_id"]]))[:3]


def read_release(source):
    source = Path(source)
    for name, expected in BLOBS.items():
        raw = (source / name).read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if actual != expected:
            raise FrameworkError("benchmark_revision_mismatch", "Official data blob differs: " + name)
    with (source / "target_papers.csv").open(newline="", encoding="utf-8-sig") as stream:
        targets = list(csv.DictReader(stream))
    references = {}
    with (source / "filtered_references.csv").open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            # contexts/intents/isInfluential belong to the citing target and are never retained.
            references.setdefault(row["targetPaperId"], []).append({
                k: row[k] for k in ("paperId", "title", "abstract", "year", "externalIds")})
    groups = json.loads((source / "ideabench_clustering.json").read_text())
    domains = {identity: name for name, ids in groups.items() for identity in ids}
    return targets, references, domains


def candidates(source, seed=SEED):
    targets, references, domains = read_release(source)
    return [{"case_id": case_identity(t["paperId"], seed), "domain": domains[t["paperId"]],
             "references": sample_references(t["paperId"], references.get(t["paperId"], []), seed)}
            for t in targets]


def build_sample(targets, references, domains, annotations, *, seed=SEED, count=12):
    if type(count) is not int or not 1 <= count <= 12:
        raise FrameworkError("benchmark_sample_invalid", "Development batch supports 1-12 frozen cases")
    if annotations.get("schema_version") != "edara.public-context-eligibility/v1" or annotations.get("seed") != seed:
        raise FrameworkError("benchmark_eligibility_invalid", "Eligibility must bind the public-context seed")
    decisions = annotations.get("decisions", {})
    pools = {"primary": [], "cross": []}
    excluded, private = [], {}
    for target in targets:
        identity = target["paperId"]
        case_id = case_identity(identity, seed)
        refs = sample_references(identity, references.get(identity, []), seed)
        decision = decisions.get(case_id)
        if (not isinstance(decision, dict) or set(decision) != {"eligible", "reason", "stratum", "references_sha256"}
                or type(decision["eligible"]) is not bool or not isinstance(decision["reason"], str)
                or not decision["reason"].strip() or decision["references_sha256"] != digest(refs)
                or decision["stratum"] not in pools):
            raise FrameworkError("benchmark_eligibility_invalid", "Every candidate needs a frozen public-reference decision")
        reason = None
        if not decision["eligible"]:
            reason = "eligibility_excluded"
        elif len(refs) != 3:
            reason = "fewer_than_three_references"
        elif not target.get("abstract_summary", "").strip() or target["abstract_summary"].startswith("err occured"):
            reason = "missing_published_reference_hypothesis"
        try:
            cutoff = f"{int(float(target['year'])) - 1:04d}-12-31"
        except (ValueError, KeyError):
            reason = "missing_target_year"
        forbidden = identity_hashes({"title": target["title"], "paperId": identity,
                                     "externalIds": _object(target.get("externalIds"))})
        if any(set(identity_hashes({**r, "paperId": r["reference_id"]})) & set(forbidden) for r in refs):
            reason = "reference_contains_target"
        if reason:
            excluded.append({"case_id": case_id, "reason": reason, "eligibility": decision})
            continue
        boundary = {"protocol": BOUNDARY_VERSION, "forbidden_identity_hashes": forbidden,
                    "cutoff_date": cutoff, "seed_document_sha256s": [
                        hashlib.sha256(reference_text(r).encode()).hexdigest() for r in refs]}
        topic = topic_text(refs)
        case = {"schema_version": SCHEMA, "case_id": case_id, "split": "development",
                "setting": {"benchmark": "IdeaBench KDD 2025", "revision": REVISION, "num_hyp": 1,
                            "num_ref": 3, "supplementary_retrieval": True},
                "topic": topic, "references": refs, "source_boundary": boundary}
        load_case(case)
        pools[decision["stratum"]].append(case)
        private[case_id] = {"case_id": case_id, "target_paper_id": identity, "domain": domains[identity],
                            "title": target["title"], "abstract": target["abstract"],
                            "abstract_summary": target["abstract_summary"], "public_case_sha256": digest(case),
                            "eligibility": decision}
    for pool in pools.values():
        pool.sort(key=lambda case: digest([seed, case["case_id"], "sample"]))
    selected = pools["primary"][:count // 2] + pools["cross"][:count - count // 2]
    chosen = {c["case_id"] for c in selected}
    remaining = sorted((c for pool in pools.values() for c in pool if c["case_id"] not in chosen),
                       key=lambda c: digest([seed, c["case_id"], "sample"]))
    selected.extend(remaining[:count-len(selected)])
    if len(selected) != count:
        raise FrameworkError("benchmark_sample_insufficient", "Insufficient eligible public-context cases; no calls authorized")
    return selected, private, excluded


def prepare(source, eligibility, output, *, seed=SEED, count=12):
    output = Path(output)
    annotations = json.loads(Path(eligibility).read_text())
    selected, private, exclusions = build_sample(*read_release(source), annotations, seed=seed, count=count)
    public = output / "public"
    for case in selected:
        publish(public / (case["case_id"] + ".json"), case)
        publish(output / "private" / (case["case_id"] + ".json"), private[case["case_id"]])
    manifest = {"schema_version": BATCH_SCHEMA, "revision": REVISION, "seed": seed, "split": "development",
                "cases": [{"case_id": c["case_id"], "sha256": digest(c)} for c in selected],
                "eligibility_sha256": digest(annotations), "planned_denominator": count,
                "budget_microusd": {"generation_per_case": 7_000_000, "generation_total": 84_000_000,
                                     "evaluation": 12_000_000, "preflight_recovery": 4_000_000, "total": 100_000_000},
                "setting": selected[0]["setting"], "comparison_scope": "development_single_candidate_with_supplementary_retrieval"}
    publish(output / "manifest.json", manifest)
    publish(output / "private" / "selection-audit.json", {"annotations": annotations, "exclusions": exclusions,
            "selected": [c["case_id"] for c in selected], "reserved": sorted(set(private)-{c["case_id"] for c in selected})})
    return manifest


def load_case(path_or_value):
    value = json.loads(Path(path_or_value).read_text()) if isinstance(path_or_value, (str, Path)) else path_or_value
    if not isinstance(value, dict) or set(value) != PUBLIC_FIELDS or value.get("schema_version") != SCHEMA:
        raise FrameworkError("benchmark_public_case_invalid", "Only the public KDD IdeaBench whitelist is accepted")
    if value["split"] != "development" or not re.fullmatch(r"ib-[0-9a-f]{24}", str(value["case_id"])):
        raise FrameworkError("benchmark_public_case_invalid", "An opaque development case ID is required")
    if value["setting"] != {"benchmark": "IdeaBench KDD 2025", "revision": REVISION,
                            "num_hyp": 1, "num_ref": 3, "supplementary_retrieval": True}:
        raise FrameworkError("benchmark_public_case_invalid", "Case setting differs from the frozen pilot")
    refs = value["references"]
    if (not isinstance(refs, list) or len(refs) != 3 or any(not isinstance(r, dict) for r in refs)
            or any(not isinstance(r.get("reference_id"), str) for r in refs)
            or len({r["reference_id"] for r in refs}) != 3):
        raise FrameworkError("benchmark_public_case_invalid", "Exactly three distinct references are required")
    for ref in refs:
        if set(ref) != REFERENCE_FIELDS or any(not isinstance(ref[k], str) or not ref[k].strip() for k in ("reference_id", "title", "abstract")):
            raise FrameworkError("benchmark_public_case_invalid", "Reference fields differ from the public whitelist")
        if not isinstance(ref['externalIds'], dict) or any(not isinstance(k, str) or not isinstance(v, str) for k,v in ref['externalIds'].items()):
            raise FrameworkError("benchmark_public_case_invalid", "Bibliographic identities must be strings")
    validate_boundary(value["source_boundary"])
    expected = [hashlib.sha256(reference_text(r).encode()).hexdigest() for r in refs]
    if expected != value["source_boundary"]["seed_document_sha256s"]:
        raise FrameworkError("benchmark_public_case_invalid", "Seed bytes differ from the frozen source boundary")
    if value["topic"] != topic_text(refs):
        raise FrameworkError("benchmark_public_case_invalid", "Task instructions must derive only from public references")
    forbidden = set(value['source_boundary']['forbidden_identity_hashes'])
    if any(set(identity_hashes({**r, 'paperId':r['reference_id']})) & forbidden for r in refs):
        raise FrameworkError("benchmark_public_case_invalid", "A seed matches the excluded target")
    return value
