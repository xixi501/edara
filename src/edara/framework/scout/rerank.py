"""Deterministic RCS hybrid reranker for Scout works and paper sections."""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Any, Callable, Mapping, Sequence

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
_HASH_DIMS = 512
_REFERENCE_YEAR = 2026
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "between", "by", "can", "do", "does",
    "for", "from", "has", "have", "how", "if", "in", "into", "is", "it", "its", "may", "more",
    "not", "of", "on", "or", "our", "over", "should", "such", "than", "that", "the", "their",
    "them", "these", "this", "those", "through", "to", "under", "using", "via", "was", "we",
    "were", "what", "when", "where", "which", "while", "who", "will", "with", "within", "without",
    "的", "了", "在", "是", "和", "与", "或", "对", "及", "中", "下", "上", "为", "以", "将", "可",
})


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(str(text or "").casefold())


def _content_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in _tokenize(text)
        if tok not in _STOPWORDS and (len(tok) >= 2 or "\u4e00" <= tok <= "\u9fff")
    }


def _item_dict(item: Mapping[str, Any] | Any) -> dict[str, Any]:
    if hasattr(item, "model_dump"):
        return dict(item.model_dump(mode="json"))
    return dict(item)


def _item_text(item: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key in ("title", "abstract", "text", "body", "claim", "mechanism", "authors"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return " ".join(parts)


def _item_tie_key(item: Mapping[str, Any]) -> str:
    for key in ("section_id", "hit_id", "paper_id", "external_id", "url", "title"):
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return ""


def _bm25_raw_and_norm(
    query_tokens: list[str],
    docs_tokens: list[list[str]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> tuple[list[float], list[float]]:
    n_docs = len(docs_tokens)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs, [0.0] * n_docs

    unique_q = list(dict.fromkeys(query_tokens))
    doc_tfs = [Counter(tokens) for tokens in docs_tokens]
    doc_lens = [len(tokens) for tokens in docs_tokens]
    avgdl = sum(doc_lens) / max(1, n_docs)

    dfs = {term: sum(1 for tf in doc_tfs if tf.get(term, 0) > 0) for term in unique_q}
    idfs = {
        term: math.log(1.0 + (n_docs - dfs[term] + 0.5) / (dfs[term] + 0.5))
        for term in unique_q
    }

    raw_scores: list[float] = []
    for tf, dl in zip(doc_tfs, doc_lens):
        if dl == 0:
            raw_scores.append(0.0)
            continue
        score = 0.0
        norm_denom = 1.0 - b + b * (dl / max(1.0, avgdl))
        for term in unique_q:
            freq = tf.get(term, 0)
            if freq <= 0:
                continue
            score += idfs[term] * (freq * (k1 + 1.0)) / (freq + k1 * norm_denom)
        raw_scores.append(score)

    max_score = max(raw_scores, default=0.0)
    if max_score <= 0.0:
        return raw_scores, [0.0] * n_docs
    return raw_scores, [s / max_score for s in raw_scores]


def _bm25_scores(query_tokens: list[str], docs_tokens: list[list[str]], *, k1: float = 1.5, b: float = 0.75) -> list[float]:
    return _bm25_raw_and_norm(query_tokens, docs_tokens, k1=k1, b=b)[1]


def _local_hash_vector(text: str, idf_weights: Mapping[str, float] | None = None) -> list[float]:
    vec = [0.0] * _HASH_DIMS
    tokens = _tokenize(text)
    if not tokens:
        return vec

    features: Counter[str] = Counter()
    for tok in tokens:
        features[f"w:{tok}"] += 1.0
        padded = f"<{tok}>"
        if len(padded) >= 3:
            for i in range(len(padded) - 2):
                features[f"g3:{padded[i:i + 3]}"] += 0.5
        if len(padded) >= 4:
            for i in range(len(padded) - 3):
                features[f"g4:{padded[i:i + 4]}"] += 0.35

    for feat, tf in features.items():
        weight = tf
        if idf_weights is not None and feat.startswith("w:"):
            weight *= idf_weights.get(feat[2:], 1.0)
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "big") % _HASH_DIMS
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        inv = 1.0 / norm
        vec = [v * inv for v in vec]
    return vec


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    cos = dot / (na * nb)
    return max(0.0, min(1.0, cos))


def _embed_scores(
    query: str,
    doc_texts: list[str],
    docs_tokens: list[list[str]],
    embed_fn: Callable[[Any], Any] | None = None,
) -> list[float]:
    n_docs = len(doc_texts)
    if n_docs == 0 or not query.strip():
        return [0.0] * n_docs

    if embed_fn is not None:
        all_inputs = [query, *doc_texts]
        vectors: list[Sequence[float]] | None = None
        try:
            batch_out = embed_fn(all_inputs)
            if (
                isinstance(batch_out, Sequence)
                and len(batch_out) == len(all_inputs)
                and isinstance(batch_out[0], Sequence)
                and not isinstance(batch_out[0], (str, bytes))
            ):
                vectors = list(batch_out)
        except TypeError:
            vectors = None
        if vectors is None:
            vectors = [embed_fn(text) for text in all_inputs]
        q_vec = vectors[0]
        return [_cosine(q_vec, d_vec) for d_vec in vectors[1:]]

    # Deterministic local TF-IDF + character n-gram hashed vector fallback.
    n_corpus = n_docs + 1
    df: Counter[str] = Counter()
    for tokens in [set(_tokenize(query)), *(set(t) for t in docs_tokens)]:
        for tok in tokens:
            df[tok] += 1
    idf_weights = {
        tok: math.log(1.0 + n_corpus / (1.0 + count))
        for tok, count in df.items()
    }
    q_vec = _local_hash_vector(query, idf_weights)
    return [_cosine(q_vec, _local_hash_vector(text, idf_weights)) for text in doc_texts]


def _parse_year(item: Mapping[str, Any]) -> int | None:
    for key in ("year", "publication_date", "published", "published_at"):
        val = item.get(key)
        if val is None:
            continue
        match = re.search(r"\b(19\d{2}|20\d{2}|21\d{2})\b", str(val))
        if match:
            return int(match.group(1))
    return None


def _parse_citations(item: Mapping[str, Any]) -> float | None:
    for key in ("citation_count", "cited_by_count", "citationCount", "citations"):
        val = item.get(key)
        if val is not None and not isinstance(val, bool):
            try:
                num = float(val)
                if math.isfinite(num) and num >= 0:
                    return num
            except (TypeError, ValueError):
                continue
    return None


def _is_open_pdf(item: Mapping[str, Any]) -> bool | None:
    explicit = item.get("is_open_pdf_candidate")
    if isinstance(explicit, bool):
        return explicit
    for key in ("open_pdf_url", "pdf_url"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return True
    url = item.get("url")
    source = item.get("source")
    if isinstance(url, str) and url.strip():
        from .admission import is_open_pdf_candidate

        return is_open_pdf_candidate(url, str(source or ""))
    if isinstance(source, str) and source.strip().lower() in {"arxiv", "arxivsearchclient"}:
        return True
    return None


def _metadata_scores(items: list[dict[str, Any]]) -> list[float]:
    if not items:
        return []
    years = [_parse_year(item) for item in items]
    cites = [_parse_citations(item) for item in items]
    open_pdfs = [_is_open_pdf(item) for item in items]

    valid_years = [y for y in years if y is not None]
    ref_year = max([_REFERENCE_YEAR, *valid_years]) if valid_years else _REFERENCE_YEAR
    valid_cites = [c for c in cites if c is not None]
    max_cite = max([10.0, *valid_cites]) if valid_cites else 10.0

    scores: list[float] = []
    for year, cite, open_pdf in zip(years, cites, open_pdfs):
        if year is None and cite is None and open_pdf is None:
            # Section-like items without bibliographic metadata stay neutral.
            scores.append(0.0)
            continue
        recency_score = (
            max(0.0, min(1.0, 1.0 - max(0, ref_year - year) / 20.0))
            if year is not None
            else 0.0
        )
        cite_score = (
            math.log1p(cite) / math.log1p(max_cite)
            if cite is not None
            else 0.0
        )
        open_pdf_score = 1.0 if open_pdf else 0.0
        scores.append(0.40 * recency_score + 0.35 * cite_score + 0.25 * open_pdf_score)
    return scores


def hybrid_rerank(
    query: str,
    items: Sequence[Mapping[str, Any] | Any],
    *,
    bm25_weight: float = 0.45,
    embed_weight: float = 0.40,
    meta_weight: float = 0.15,
    embed_fn: Callable[[Any], Any] | None = None,
) -> list[dict[str, Any]]:
    """Deterministically rerank works or paper sections using BM25 + semantic + metadata."""
    normalized = [_item_dict(item) for item in items]
    if not normalized:
        return []

    query_str = str(query or "")
    query_tokens = _tokenize(query_str)
    query_content = _content_tokens(query_str)
    doc_texts = [_item_text(item) for item in normalized]
    docs_tokens = [_tokenize(text) for text in doc_texts]

    bm25_raw, bm25 = _bm25_raw_and_norm(query_tokens, docs_tokens)
    embed = _embed_scores(query_str, doc_texts, docs_tokens, embed_fn=embed_fn)
    meta = _metadata_scores(normalized)

    scored: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for idx, (item, b_raw, b_score, e_score, m_score, doc_text) in enumerate(
        zip(normalized, bm25_raw, bm25, embed, meta, doc_texts)
    ):
        total = float(bm25_weight) * b_score + float(embed_weight) * e_score + float(meta_weight) * m_score
        doc_content = _content_tokens(doc_text)
        title_content = _content_tokens(str(item.get("title") or ""))
        lex_overlap = len(query_content & doc_content) if query_content else 0
        title_overlap = len(query_content & title_content) if query_content else 0
        ranked_item = {
            **item,
            "_rerank_score": round(total, 8),
            "_bm25_raw": round(float(b_raw), 6),
            "_lexical_overlap": int(lex_overlap),
            "_title_overlap": int(title_overlap),
        }
        tie_key = (-round(total, 8), -round(b_score, 8), -round(e_score, 8), _item_tie_key(item), idx)
        scored.append((tie_key, ranked_item))

    scored.sort(key=lambda pair: pair[0])
    return [pair[1] for pair in scored]


def filter_by_lexical_floor(
    ranked: Sequence[Mapping[str, Any]],
    query: str,
    *,
    min_overlap: int = 1,
    min_keep: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop clearly off-topic candidates with zero content-token overlap against the topic query.

    For rich queries (>=4 content terms), prefers candidates with >=2 content overlaps or >=1 title
    overlap, falling back smoothly to >=min_overlap if fewer than ``min_keep`` survive.
    """
    items = [dict(it) for it in ranked]
    if not items:
        return [], []
    query_content = _content_tokens(query)
    if not query_content:
        return items, []

    strict_mode = len(query_content) >= 4 and min_overlap >= 1
    kept: list[dict[str, Any]] = []
    soft_pool: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for item in items:
        lex = item.get("_lexical_overlap")
        title_ov = item.get("_title_overlap")
        if lex is None or title_ov is None:
            doc_content = _content_tokens(_item_text(item))
            title_content = _content_tokens(str(item.get("title") or ""))
            lex = len(query_content & doc_content)
            title_ov = len(query_content & title_content)
            item["_lexical_overlap"] = int(lex)
            item["_title_overlap"] = int(title_ov)
        if strict_mode:
            if int(lex) >= 2 or int(title_ov) >= 1:
                kept.append(item)
            elif int(lex) >= int(min_overlap):
                soft_pool.append(item)
            else:
                excluded.append({
                    "hit_id": item.get("hit_id") or item.get("external_id") or item.get("title"),
                    "title": item.get("title"),
                    "reason": "lexical_floor_zero_overlap",
                    "lexical_overlap": int(lex),
                })
        else:
            if int(lex) >= int(min_overlap):
                kept.append(item)
            else:
                excluded.append({
                    "hit_id": item.get("hit_id") or item.get("external_id") or item.get("title"),
                    "title": item.get("title"),
                    "reason": "lexical_floor_zero_overlap",
                    "lexical_overlap": int(lex),
                })

    if strict_mode:
        if min_keep > 0 and len(kept) < min_keep and soft_pool:
            needed = min_keep - len(kept)
            kept.extend(soft_pool[:needed])
            for dropped in soft_pool[needed:]:
                excluded.append({
                    "hit_id": dropped.get("hit_id") or dropped.get("external_id") or dropped.get("title"),
                    "title": dropped.get("title"),
                    "reason": "lexical_floor_weak_overlap",
                    "lexical_overlap": int(dropped.get("_lexical_overlap", 0)),
                })
        elif not kept and soft_pool:
            kept.extend(soft_pool)
        else:
            for dropped in soft_pool:
                excluded.append({
                    "hit_id": dropped.get("hit_id") or dropped.get("external_id") or dropped.get("title"),
                    "title": dropped.get("title"),
                    "reason": "lexical_floor_weak_overlap",
                    "lexical_overlap": int(dropped.get("_lexical_overlap", 0)),
                })
    return kept, excluded
