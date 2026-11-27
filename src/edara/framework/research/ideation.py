"""Stage 3a ContraCrow contradiction extraction, divergent ideation, Proximity dedup,
randomized-flip Pairwise Elo tournament, and Evolution refinement.
"""
from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import math
import random
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from .models import P2IdeaDraft

DEFAULT_PROXIMITY_THRESHOLD = 0.82
DEFAULT_ELO_RATING = 1500.0
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")

CONTRACROW_SYSTEM = (
    "You are ContraCrow, a scientific contradiction extractor. Given admitted evidence items, "
    "identify pairs of claims that conflict or hold only under incompatible conditions. "
    'Return JSON: {"contradictions":[{"claim_a_id":"...","claim_b_id":"...","conflict_summary":"...","condition_gap":"..."}]}.'
)

DIVERGENT_IDEA_SYSTEM = (
    "You are an independent scientific ideation agent. Given a topic contract, a seed scientific "
    "contradiction triplet, and admitted evidence, propose ONE concrete, orthogonal P2IdeaDraft "
    "mechanism (do not repeat other candidate angles) with falsifiable prediction and falsifier "
    "that directly addresses every required research question in topic_contract.payload.questions "
    "and respects user_constraints. Return JSON matching P2IdeaDraft."
)

ELO_PAIR_SYSTEM = (
    "Compare Candidate A and Candidate B strictly on scientific mechanism, decisive falsifiability, "
    "evidence grounding, and non-trivial research value. "
    'Return JSON: {"winner":"A|B|tie","rationale":"...","contrast_basis":{"covered_by_prior_work":"...",'
    '"new_prediction_or_test":"...","research_value":"...","boundary":"..."}}.'
)

EVOLUTION_SYSTEM = (
    "Refine the top-ranked candidate idea in one focused evolution pass to sharpen its mechanism, "
    "coverage of all required research questions, boundary conditions, and falsifier against the "
    "supplied contradictions and Elo feedback. Return JSON matching P2IdeaDraft."
)


class ContradictionTriplet(Contract):
    claim_a_id: str = Field(min_length=1)
    claim_b_id: str = Field(min_length=1)
    conflict_summary: str = Field(min_length=3)
    condition_gap: str = Field(min_length=3)

    @model_validator(mode="after")
    def distinct_claims(self):
        if self.claim_a_id == self.claim_b_id:
            raise ValueError("claim_a_id and claim_b_id must be distinct")
        return self


class ContraCrowOutput(Contract):
    contradictions: tuple[ContradictionTriplet, ...] = ()


class PairwiseMatchOutput(Contract):
    winner: Literal["A", "B", "tie"]
    rationale: str = Field(min_length=3)
    contrast_basis: dict[str, Any] | str


def _as_dict(item: Any) -> dict[str, Any]:
    if hasattr(item, "model_dump"):
        return dict(item.model_dump(mode="json"))
    if isinstance(item, Mapping):
        return dict(item)
    return {"value": str(item)}


def _decode_json_result(raw: Any) -> Any:
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        return json.loads(text)
    return raw


def _invoke_client_sync(client: Any, system: str, user_payload: Any, *, job_id: str, kind: str) -> Any:
    user = user_payload if isinstance(user_payload, str) else json.dumps(user_payload, ensure_ascii=False, sort_keys=True)
    if callable(client) and not hasattr(client, "complete_json") and not hasattr(client, "acomplete_json"):
        raw = client(system, user, job_id=job_id, kind=kind)
    elif hasattr(client, "complete_json"):
        try:
            raw = client.complete_json(system, user, job_id=job_id, kind=kind)
        except TypeError:
            raw = client.complete_json(system, user)
    elif hasattr(client, "acomplete_json"):
        coro = client.acomplete_json(system, user, job_id=job_id, kind=kind)
        raw = asyncio.run(coro)
    else:
        raise FrameworkError("ideation_client_invalid", "Client must expose complete_json, acomplete_json, or be callable")
    if inspect.isawaitable(raw):
        raw = asyncio.run(raw)
    return _decode_json_result(raw)


_IDEATION_CONTRACT_KINDS = frozenset({
    "contracrow_extract",
    "p2_divergent_ideation",
    "divergent_ideation",
    "p2_pairwise_elo",
    "pairwise_elo",
    "p2_evolve_candidate",
    "evolution_refine",
})


def _unwrap_ideation_client(client: Any) -> Any:
    target = client
    for _ in range(8):
        inner = getattr(target, "_inner", None)
        if inner is None or inner is target:
            break
        target = inner
    return target


def _resolve_ideation_contract(client: Any, kind: str, user: str) -> Any:
    if kind not in _IDEATION_CONTRACT_KINDS:
        return None
    target = _unwrap_ideation_client(client)
    is_live = getattr(target, "db", None) is not None and getattr(target, "profile", None) is not None
    declares_contract = False
    for attr in ("acomplete_json", "complete_json"):
        fn = getattr(target, attr, None)
        if fn is not None:
            try:
                if "output_contract" in inspect.signature(fn).parameters:
                    declares_contract = True
                    break
            except (TypeError, ValueError):
                pass
    if not declares_contract and callable(target) and not hasattr(target, "complete_json") and not hasattr(target, "acomplete_json"):
        try:
            if "output_contract" in inspect.signature(target).parameters:
                declares_contract = True
        except (TypeError, ValueError):
            pass
    if not (is_live or declares_contract):
        return None
    from ..execution.output_catalog import contract_for_call

    return contract_for_call(kind, user)


async def _invoke_client_async(
    client: Any,
    system: str,
    user_payload: Any,
    *,
    job_id: str,
    kind: str,
    validator: Callable[[Any], Any] | None = None,
) -> Any:
    if not (hasattr(client, "acomplete_json") or hasattr(client, "complete_json") or callable(client)):
        raise FrameworkError("ideation_client_invalid", "Client must expose complete_json, acomplete_json, or be callable")
    from ..execution.correction import acomplete_validated

    user = user_payload if isinstance(user_payload, str) else json.dumps(user_payload, ensure_ascii=False, sort_keys=True)
    contract = _resolve_ideation_contract(client, kind, user)
    eff_validator = validator if validator is not None else (lambda raw: raw)
    return await acomplete_validated(
        client,
        system,
        user,
        job_id=job_id,
        kind=kind,
        validator=eff_validator,
        output_contract=contract,
    )


def extract_contradictions_contracrow(
    client: Any,
    evidence_items: Sequence[Mapping[str, Any] | Any],
    *,
    job_id: str = "contracrow-1",
) -> list[ContradictionTriplet]:
    """Extract scientific contradiction triplets across admitted evidence in 1 lightweight LLM call."""
    items = [_as_dict(item) for item in (evidence_items or ())]
    if len(items) < 2:
        return []
    valid_ids = {
        str(item.get("evidence_id") or item.get("claim_id") or item.get("id"))
        for item in items
        if item.get("evidence_id") or item.get("claim_id") or item.get("id")
    }
    raw = _invoke_client_sync(
        client,
        CONTRACROW_SYSTEM,
        {"evidence_items": items},
        job_id=job_id,
        kind="contracrow_extract",
    )
    if isinstance(raw, list):
        raw = {"contradictions": raw}
    try:
        parsed = ContraCrowOutput.model_validate(raw)
    except Exception as exc:
        raise FrameworkError("contracrow_output_invalid", f"Invalid ContraCrow output: {exc}") from exc
    triplets: list[ContradictionTriplet] = []
    for item in parsed.contradictions:
        if valid_ids and (item.claim_a_id not in valid_ids or item.claim_b_id not in valid_ids):
            raise FrameworkError(
                "contracrow_reference_invalid",
                f"Contradiction cites unknown evidence id: {item.claim_a_id}, {item.claim_b_id}",
            )
        triplets.append(item)
    return triplets


async def aextract_contradictions_contracrow(
    client: Any,
    evidence_items: Sequence[Mapping[str, Any] | Any],
    *,
    job_id: str = "contracrow-1",
) -> list[ContradictionTriplet]:
    """Async variant of ContraCrow contradiction extraction."""
    items = [_as_dict(item) for item in (evidence_items or ())]
    if len(items) < 2:
        return []
    valid_ids = {
        str(item.get("evidence_id") or item.get("claim_id") or item.get("id"))
        for item in items
        if item.get("evidence_id") or item.get("claim_id") or item.get("id")
    }
    def _validate_contracrow(raw: Any) -> list[ContradictionTriplet]:
        if isinstance(raw, list):
            raw = {"contradictions": raw}
        try:
            parsed = ContraCrowOutput.model_validate(raw)
        except Exception as exc:
            raise FrameworkError("contracrow_output_invalid", f"Invalid ContraCrow output: {exc}") from exc
        for item in parsed.contradictions:
            if valid_ids and (item.claim_a_id not in valid_ids or item.claim_b_id not in valid_ids):
                raise FrameworkError(
                    "contracrow_reference_invalid",
                    f"Contradiction cites unknown evidence id: {item.claim_a_id}, {item.claim_b_id}",
                )
        return list(parsed.contradictions)

    return await _invoke_client_async(
        client,
        CONTRACROW_SYSTEM,
        {"evidence_items": items},
        job_id=job_id,
        kind="contracrow_extract",
        validator=_validate_contracrow,
    )


def _normalize_idea_draft(raw: Any, index: int, evidence_ids: list[str]) -> P2IdeaDraft:
    if isinstance(raw, P2IdeaDraft):
        return raw
    if isinstance(raw, Mapping) and isinstance(raw.get("ideas"), list) and raw["ideas"]:
        raw = raw["ideas"][0]
    if not isinstance(raw, Mapping):
        raise FrameworkError("ideation_output_invalid", "Divergent ideation must return a JSON object")
    candidate = dict(raw)
    candidate.setdefault("gap_id", f"gap-contracrow-{index + 1}")
    if not candidate.get("evidence_ids") and evidence_ids:
        candidate["evidence_ids"] = tuple(evidence_ids)
    try:
        return P2IdeaDraft.model_validate(candidate)
    except Exception as exc:
        raise FrameworkError("ideation_output_invalid", f"Invalid P2IdeaDraft: {exc}") from exc


def _build_divergent_prompt_payload(
    index: int,
    num_candidates: int,
    topic_contract: Mapping[str, Any] | Any,
    contradictions: Sequence[ContradictionTriplet | Mapping[str, Any]],
    admitted_evidence: Sequence[Mapping[str, Any] | Any],
) -> tuple[dict[str, Any], list[str]]:
    topic = _as_dict(topic_contract)
    contras = [_as_dict(c) for c in (contradictions or ())]
    evidence = [_as_dict(e) for e in (admitted_evidence or ())]
    seed = contras[index % len(contras)] if contras else None
    ev_ids = [str(e.get("evidence_id") or e.get("id")) for e in evidence if e.get("evidence_id") or e.get("id")]
    payload = {
        "candidate_index": index,
        "total_candidates": num_candidates,
        "orthogonal_directive": f"Produce orthogonal candidate #{index + 1} of {num_candidates} with a distinct mechanism.",
        "topic_contract": topic,
        "seed_contradiction": seed,
        "all_contradictions": contras,
        "admitted_evidence": evidence,
    }
    return payload, ev_ids


async def agenerate_divergent_ideas(
    clients: Any,
    topic_contract: Mapping[str, Any] | Any,
    contradictions: Sequence[ContradictionTriplet | Mapping[str, Any]],
    admitted_evidence: Sequence[Mapping[str, Any] | Any],
    *,
    num_candidates: int = 3,
    job_prefix: str = "ideation-divergent",
) -> list[P2IdeaDraft]:
    """Generate 3-4 concurrent orthogonal P2IdeaDrafts seeded from ContraCrow contradictions."""
    if num_candidates < 1:
        return []
    client_list = list(clients) if isinstance(clients, Sequence) and not isinstance(clients, (str, bytes)) else [clients]
    if not client_list:
        raise FrameworkError("ideation_client_missing", "At least one ideation client is required")

    async def _one(idx: int) -> P2IdeaDraft:
        payload, ev_ids = _build_divergent_prompt_payload(
            idx, num_candidates, topic_contract, contradictions, admitted_evidence
        )
        client = client_list[idx % len(client_list)]
        return await _invoke_client_async(
            client,
            DIVERGENT_IDEA_SYSTEM,
            payload,
            job_id=f"{job_prefix}-{idx + 1}",
            kind="p2_divergent_ideation",
            validator=lambda raw, _idx=idx, _ev=ev_ids: _normalize_idea_draft(raw, _idx, _ev),
        )

    results = await asyncio.gather(*(_one(i) for i in range(num_candidates)), return_exceptions=True)
    valid: list[P2IdeaDraft] = []
    errors: list[Exception] = []
    for res in results:
        if isinstance(res, BaseException):
            if not isinstance(res, Exception):
                raise res
            errors.append(res)
        else:
            valid.append(res)
    if not valid and errors:
        raise errors[0]
    return valid


def generate_divergent_ideas(
    clients: Any,
    topic_contract: Mapping[str, Any] | Any,
    contradictions: Sequence[ContradictionTriplet | Mapping[str, Any]],
    admitted_evidence: Sequence[Mapping[str, Any] | Any],
    *,
    num_candidates: int = 3,
    job_prefix: str = "ideation-divergent",
) -> list[P2IdeaDraft]:
    """Concurrent divergent ideation returning orthogonal P2IdeaDrafts seeded from contradictions."""
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        return asyncio.run(
            agenerate_divergent_ideas(
                clients,
                topic_contract,
                contradictions,
                admitted_evidence,
                num_candidates=num_candidates,
                job_prefix=job_prefix,
            )
        )
    # Already inside a running event loop: execute concurrently via bounded thread pool.
    client_list = list(clients) if isinstance(clients, Sequence) and not isinstance(clients, (str, bytes)) else [clients]
    if not client_list:
        raise FrameworkError("ideation_client_missing", "At least one ideation client is required")

    def _one_sync(idx: int) -> P2IdeaDraft:
        payload, ev_ids = _build_divergent_prompt_payload(
            idx, num_candidates, topic_contract, contradictions, admitted_evidence
        )
        client = client_list[idx % len(client_list)]
        raw = _invoke_client_sync(
            client,
            DIVERGENT_IDEA_SYSTEM,
            payload,
            job_id=f"{job_prefix}-{idx + 1}",
            kind="p2_divergent_ideation",
        )
        return _normalize_idea_draft(raw, idx, ev_ids)

    with ThreadPoolExecutor(max_workers=max(1, min(num_candidates, 4))) as pool:
        return list(pool.map(_one_sync, range(num_candidates)))


def _candidate_text(candidate: Any) -> str:
    data = _as_dict(candidate)
    if "payload" in data and isinstance(data["payload"], Mapping):
        data = dict(data["payload"])
    parts: list[str] = []
    for key in ("title", "mechanism", "prediction", "falsifier", "hypothesis", "objective", "claim"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    for key in ("steps", "validation"):
        value = data.get(key)
        if isinstance(value, (list, tuple)):
            parts.extend(str(item).strip() for item in value if str(item).strip())
    return " ".join(parts) if parts else json.dumps(data, sort_keys=True, ensure_ascii=False)


def _tokenize_ngrams(text: str) -> Counter[str]:
    tokens = _TOKEN_RE.findall(text.casefold())
    counts: Counter[str] = Counter()
    for tok in tokens:
        counts[f"w:{tok}"] += 1.0
        padded = f"<{tok}>"
        for i in range(max(0, len(padded) - 2)):
            counts[f"g3:{padded[i:i + 3]}"] += 0.35
    for a, b in zip(tokens, tokens[1:]):
        counts[f"bi:{a}_{b}"] += 0.75
    return counts


def _sparse_cosine(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(val * b.get(key, 0.0) for key, val in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _dense_cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def proximity_dedup(
    candidates: Sequence[Any],
    *,
    threshold: float = DEFAULT_PROXIMITY_THRESHOLD,
    embed_fn: Callable[[Any], Any] | None = None,
) -> tuple[list[Any], list[Any]]:
    """Deterministic 0-LLM cosine similarity deduplication (tau_intra = 0.82)."""
    items = list(candidates or ())
    if len(items) <= 1:
        return items, []
    texts = [_candidate_text(item) for item in items]

    if embed_fn is not None:
        vectors: list[Sequence[float]] | None = None
        try:
            batch = embed_fn(texts)
            if (
                isinstance(batch, Sequence)
                and len(batch) == len(texts)
                and isinstance(batch[0], Sequence)
                and not isinstance(batch[0], (str, bytes))
            ):
                vectors = list(batch)
        except TypeError:
            vectors = None
        if vectors is None:
            vectors = [embed_fn(text) for text in texts]
        kept: list[Any] = []
        kept_vecs: list[Sequence[float]] = []
        rejected: list[Any] = []
        for item, vec in zip(items, vectors):
            if any(_dense_cosine(vec, kvec) >= threshold for kvec in kept_vecs):
                rejected.append(item)
            else:
                kept.append(item)
                kept_vecs.append(vec)
        return kept, rejected

    # Exact deterministic TF-IDF + bigram + char-3gram vector fallback (0 LLM).
    term_counters = [_tokenize_ngrams(text) for text in texts]
    n_docs = len(term_counters)
    df: Counter[str] = Counter()
    for counter in term_counters:
        for feat in counter:
            df[feat] += 1
    tfidf_vecs: list[dict[str, float]] = []
    for counter in term_counters:
        vec = {
            feat: tf * (1.0 + math.log((1.0 + n_docs) / (1.0 + df[feat])))
            for feat, tf in counter.items()
        }
        tfidf_vecs.append(vec)

    kept_sparse: list[Any] = []
    kept_sparse_vecs: list[dict[str, float]] = []
    rejected_sparse: list[Any] = []
    for item, vec in zip(items, tfidf_vecs):
        if any(_sparse_cosine(vec, kvec) >= threshold for kvec in kept_sparse_vecs):
            rejected_sparse.append(item)
        else:
            kept_sparse.append(item)
            kept_sparse_vecs.append(vec)
    return kept_sparse, rejected_sparse


def _candidate_id(candidate: Any, index: int) -> str:
    data = _as_dict(candidate)
    for key in ("version_id", "artifact_id", "candidate_id", "title"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return f"candidate-{index}"


def _validate_elo_raw(raw: Any) -> PairwiseMatchOutput:
    if not isinstance(raw, Mapping):
        raise FrameworkError("elo_output_invalid", "Pairwise Elo judgment must be a JSON object")
    normalized = dict(raw)
    winner_raw = str(normalized.get("winner", "")).strip()
    if winner_raw in {"first", "left"}:
        winner_raw = "A"
    elif winner_raw in {"second", "right"}:
        winner_raw = "B"
    normalized["winner"] = winner_raw
    if not normalized.get("contrast_basis"):
        normalized["contrast_basis"] = normalized.get("rationale") or "Pairwise comparison contrast"
    if not normalized.get("rationale"):
        normalized["rationale"] = str(normalized["contrast_basis"])
    try:
        return PairwiseMatchOutput.model_validate(normalized)
    except Exception as exc:
        raise FrameworkError("elo_output_invalid", f"Invalid Elo match output: {exc}") from exc


def _build_elo_specs(items: list[Any], rng: random.Random | None) -> list[dict[str, Any]]:
    rng_obj = rng if rng is not None else random.Random(0)
    specs: list[dict[str, Any]] = []
    for match_idx, (i, j) in enumerate(itertools.combinations(range(len(items)), 2)):
        flip = bool(rng_obj.choice([True, False]))
        first_idx, second_idx = (j, i) if flip else (i, j)
        specs.append({
            "match_idx": match_idx,
            "pair": (i, j),
            "flip": flip,
            "first_idx": first_idx,
            "second_idx": second_idx,
            "first_payload": _as_dict(items[first_idx]),
            "second_payload": _as_dict(items[second_idx]),
        })
    return specs


def _score_elo_matches(
    items: list[Any],
    specs: list[dict[str, Any]],
    parsed_list: list[PairwiseMatchOutput],
    *,
    k_factor: float,
    initial_rating: float,
) -> dict[str, Any]:
    ratings = [float(initial_rating) for _ in items]
    ids = [_candidate_id(item, i) for i, item in enumerate(items)]
    matches: list[dict[str, Any]] = []
    contrast_bases: dict[int, list[Any]] = {i: [] for i in range(len(items))}

    for spec, parsed in zip(specs, parsed_list):
        i, j = spec["pair"]
        first_idx, second_idx = spec["first_idx"], spec["second_idx"]
        expected_first = 1.0 / (1.0 + 10.0 ** ((ratings[second_idx] - ratings[first_idx]) / 400.0))
        score_first = 1.0 if parsed.winner == "A" else (0.0 if parsed.winner == "B" else 0.5)
        ratings[first_idx] += k_factor * (score_first - expected_first)
        ratings[second_idx] += k_factor * ((1.0 - score_first) - (1.0 - expected_first))

        winner_index = (
            first_idx if parsed.winner == "A" else (second_idx if parsed.winner == "B" else None)
        )
        contrast_bases[first_idx].append(parsed.contrast_basis)
        contrast_bases[second_idx].append(parsed.contrast_basis)
        matches.append({
            "pair": (i, j),
            "presented_order": (first_idx, second_idx),
            "flipped": spec["flip"],
            "presented_winner": parsed.winner,
            "winner_index": winner_index,
            "winner_id": ids[winner_index] if winner_index is not None else None,
            "rationale": parsed.rationale,
            "contrast_basis": parsed.contrast_basis,
        })

    order = sorted(range(len(items)), key=lambda idx: (-ratings[idx], idx))
    rankings = [
        {
            "index": idx,
            "id": ids[idx],
            "elo": round(ratings[idx], 4),
            "candidate": items[idx],
            "contrast_bases": contrast_bases[idx],
        }
        for idx in order
    ]
    return {
        "ratings": {ids[idx]: round(ratings[idx], 4) for idx in range(len(items))},
        "scores_by_index": {idx: round(ratings[idx], 4) for idx in range(len(items))},
        "ranked_candidates": [items[idx] for idx in order],
        "rankings": rankings,
        "matches": matches,
        "contrast_bases": {ids[idx]: contrast_bases[idx] for idx in range(len(items))},
    }


def pairwise_elo_tournament(
    client: Any,
    candidates: Sequence[Any],
    *,
    rng: random.Random | None = None,
    k_factor: float = 32.0,
    initial_rating: float = DEFAULT_ELO_RATING,
    job_prefix: str = "ideation-elo",
) -> dict[str, Any]:
    """Run all unordered pairs with randomized (A, B)/(B, A) order to cancel position bias."""
    items = list(candidates or ())
    specs = _build_elo_specs(items, rng)
    parsed_list: list[PairwiseMatchOutput] = []
    for spec in specs:
        raw = _invoke_client_sync(
            client,
            ELO_PAIR_SYSTEM,
            {
                "candidate_A": spec["first_payload"],
                "candidate_B": spec["second_payload"],
                "pair_index": spec["match_idx"],
            },
            job_id=f"{job_prefix}-{spec['match_idx'] + 1}",
            kind="p2_pairwise_elo",
        )
        parsed_list.append(_validate_elo_raw(raw))
    return _score_elo_matches(items, specs, parsed_list, k_factor=k_factor, initial_rating=initial_rating)


async def apairwise_elo_tournament(
    client: Any,
    candidates: Sequence[Any],
    *,
    rng: random.Random | None = None,
    k_factor: float = 32.0,
    initial_rating: float = DEFAULT_ELO_RATING,
    job_prefix: str = "ideation-elo",
) -> dict[str, Any]:
    """Async variant of pairwise Elo tournament safe inside an active event loop."""
    items = list(candidates or ())
    specs = _build_elo_specs(items, rng)

    async def _eval_pair(spec: dict[str, Any]) -> PairwiseMatchOutput:
        return await _invoke_client_async(
            client,
            ELO_PAIR_SYSTEM,
            {
                "candidate_A": spec["first_payload"],
                "candidate_B": spec["second_payload"],
                "pair_index": spec["match_idx"],
            },
            job_id=f"{job_prefix}-{spec['match_idx'] + 1}",
            kind="p2_pairwise_elo",
            validator=_validate_elo_raw,
        )

    if not specs:
        return _score_elo_matches(items, [], [], k_factor=k_factor, initial_rating=initial_rating)
    results = await asyncio.gather(*(_eval_pair(spec) for spec in specs), return_exceptions=True)
    valid_specs: list[dict[str, Any]] = []
    valid_parsed: list[PairwiseMatchOutput] = []
    errors: list[Exception] = []
    for spec, res in zip(specs, results):
        if isinstance(res, BaseException):
            if not isinstance(res, Exception):
                raise res
            errors.append(res)
        else:
            valid_specs.append(spec)
            valid_parsed.append(res)
    if not valid_parsed and errors:
        raise errors[0]
    return _score_elo_matches(items, valid_specs, valid_parsed, k_factor=k_factor, initial_rating=initial_rating)


def evolve_top_candidates(
    client: Any,
    top_candidates: Sequence[Any],
    elo_scores: Mapping[Any, float] | Sequence[float] | None = None,
    contradictions: Sequence[ContradictionTriplet | Mapping[str, Any]] = (),
    *,
    job_prefix: str = "ideation-evolve",
) -> list[P2IdeaDraft]:
    """Run 1 optional Evolution refinement round on top-ranked candidates before Funnel Stage-2."""
    contras = [_as_dict(c) for c in (contradictions or ())]
    evolved: list[P2IdeaDraft] = []
    for idx, cand in enumerate(top_candidates or ()):
        cand_dict = _as_dict(cand)
        cid = _candidate_id(cand, idx)
        if isinstance(elo_scores, Mapping):
            score = elo_scores.get(cid, elo_scores.get(idx))
        elif isinstance(elo_scores, Sequence) and idx < len(elo_scores):
            score = elo_scores[idx]
        else:
            score = None
        raw = _invoke_client_sync(
            client,
            EVOLUTION_SYSTEM,
            {
                "candidate": cand_dict,
                "elo_score": score,
                "contradictions": contras,
            },
            job_id=f"{job_prefix}-{idx + 1}",
            kind="p2_evolve_candidate",
        )
        ev_ids = list(cand_dict.get("evidence_ids") or ())
        evolved.append(_normalize_idea_draft(raw, idx, ev_ids))
    return evolved


async def aevolve_top_candidates(
    client: Any,
    top_candidates: Sequence[Any],
    elo_scores: Mapping[Any, float] | Sequence[float] | None = None,
    contradictions: Sequence[ContradictionTriplet | Mapping[str, Any]] = (),
    *,
    job_prefix: str = "ideation-evolve",
) -> list[P2IdeaDraft]:
    """Async variant of Evolution refinement safe inside an active event loop."""
    contras = [_as_dict(c) for c in (contradictions or ())]
    items = list(top_candidates or ())

    async def _one(idx: int, cand: Any) -> P2IdeaDraft:
        cand_dict = _as_dict(cand)
        cid = _candidate_id(cand, idx)
        if isinstance(elo_scores, Mapping):
            score = elo_scores.get(cid, elo_scores.get(idx))
        elif isinstance(elo_scores, Sequence) and idx < len(elo_scores):
            score = elo_scores[idx]
        else:
            score = None
        ev_ids = list(cand_dict.get("evidence_ids") or ())
        return await _invoke_client_async(
            client,
            EVOLUTION_SYSTEM,
            {
                "candidate": cand_dict,
                "elo_score": score,
                "contradictions": contras,
            },
            job_id=f"{job_prefix}-{idx + 1}",
            kind="p2_evolve_candidate",
            validator=lambda raw, _idx=idx, _ev=ev_ids: _normalize_idea_draft(raw, _idx, _ev),
        )

    if not items:
        return []
    results = await asyncio.gather(*(_one(idx, cand) for idx, cand in enumerate(items)), return_exceptions=True)
    valid: list[P2IdeaDraft] = []
    errors: list[Exception] = []
    for res in results:
        if isinstance(res, BaseException):
            if not isinstance(res, Exception):
                raise res
            errors.append(res)
        else:
            valid.append(res)
    if not valid and errors:
        raise errors[0]
    return valid
