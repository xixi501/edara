"""Zero-drift canonical human-readable research dossier compiler, 1:1 Chinese translator, and exporters.

Layer A (100% deterministic, zero LLM):
  Assembles an 8-section Academic Research Proposal & Experiment Blueprint verbatim from the
  approved TopicContract, Idea, Method, Proposal, and ExperimentPlan records in research.db.
  - Strips machine-executable ExperimentPlan.protocol prompts into a collapsed technical appendix.
  - Maps raw evidence IDs (ev-xxxx / e94-xxxx) deterministically to sequential citations [1]..[N].
  - Formats experimental arms, alternative explanations, statistical analysis parameters, and
    resource requirements as clean structured tables.

Layer B (1:1 field-aligned faithful Chinese translation + deterministic alignment audit):
  Translates canonical English blocks 1:1 into faithful academic Chinese (never summarizing or
  rewriting), runs deterministic checks on block count, [k] citation marker preservation, and
  quantitative anchor preservation, retries any drifted block once, and caches results in a
  read-only sidecar JSON under <workspace>/deliveries/ without ever mutating research.db.

Layer C (Exporters):
  Renders bilingual (中英对照), zh (纯中文), or en (英文审定原稿) Markdown and standalone
  print-ready HTML (with @media print rules for clean PDF export).
"""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import hashlib
import html as _html
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Literal
from urllib.parse import quote as _url_quote
import urllib.error
import urllib.request

from ..domain.epistemic import _CITED_RE, _INTERPRETATION_RE, _OBSERVED_RE
from ..execution.read_scope import scoped_read
from ..execution.store import canonical, has_table, now, rows
from ..policy import tree_store
from ..research import design_oversight
from ..research.service import ResearchService
from ..storage.readonly import is_readonly_workspace

DOSSIER_SCHEMA = "edara.human-dossier/v1"
TRANSLATION_SCHEMA = "edara.human-dossier-translation/v1"

_UNVERIFIED_EXTERNAL_RE = re.compile(r"\[\s*unverified[\s_]+external[\s_]+feedback\s*\]", re.IGNORECASE)
_METHOD_PROPOSAL_RE = re.compile(r"\[\s*method[\s_]+proposal\s*\]", re.IGNORECASE)
_OUTCOME_TO_DISPOSITION = {
    "supported": "positive_supported",
    "falsified": "negative_refuted",
    "inconclusive": "inconclusive_underpowered",
    "failed_execution": "execution_failed",
    "infra_error": "execution_failed",
}

# Matches framework evidence identifiers such as ev-66319c56ba8add1f48ea3d18 or e94-abcdef123456.
_EVIDENCE_ID_RE = re.compile(r"\b(?:ev|e\d+)-[0-9a-f]{8,64}\b")
_PAREN_EVIDENCE_GROUP_RE = re.compile(
    r"\(\s*(?:(?:ev|e\d+)-[0-9a-f]{8,64}(?:\s*[,;]\s*(?:ev|e\d+)-[0-9a-f]{8,64})*)\s*\)"
)
_CITATION_BRACKET_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_NUMERIC_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:,\d{3})*(?:\.\d+)?)")
_GENERIC_HEADING_RE = re.compile(r"^(?:step|arm|rule|stage|phase|item|步骤|实验臂|规则)\s*\d+$", re.IGNORECASE)
_LEADING_STEP_PREFIX_RE = re.compile(r"^(?:(?:step|步骤)\s*\d+\s*[:.\-—–·)\]]\s*|\(\d+\)\s*|\d+[.)]\s*)", re.IGNORECASE)
_DOSSIER_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "under", "are", "was",
    "were", "has", "have", "had", "not", "but", "can", "will", "would", "should", "may", "might",
    "its", "their", "our", "than", "then", "also", "such", "when", "where", "which", "while",
    "between", "across", "within", "without", "using", "used", "each", "both", "more", "most",
    "all", "any", "only", "same", "other", "whether", "how", "what", "why",
})
_EN_DISCLAIMER_SENT_RE = re.compile(
    r"^(?:"
    r"this\s+(?:is\s+a\s+)?prospective\s+(?:design|plan|proposal|experiment\s*plan|specification|comparison)(?:[^.]{0,90})?(?:not\s+a\s+validity\s+claim|no\s+validity\s+claim|not\s+an\s+execution\s+commitment|unexecuted|not\s+validated|no\s+experiments?\s+have\s+been\s+executed)"
    r"|(?:this\s+(?:plan|proposal|design|stage|protocol)\s+)?(?:reports?|claims?|makes?)\s+no\s+(?:executed\s+|observed\s+|empirical\s+|numeric(?:al)?\s+)?(?:results?|validity\s+claims?|execution|outcomes?)(?:[^.]{0,90})?"
    r"|no\s+(?:experiments?|runs?|results?|execution|randomization|validity(?:\s+claims?)?)\s+(?:have\s+been\s+|has\s+been\s+|are\s+|is\s+)?(?:executed|performed|observed|claimed|reported)(?:[^.]{0,90})?"
    r"|(?:no\s+)?execution\s+is\s+(?:not\s+)?claimed"
    r"|these\s+are\s+prospective\s+(?:allocation|design|evaluation)\s+rules?"
    r")\.?$",
    re.IGNORECASE,
)
_ZH_DISCLAIMER_SENT_RE = re.compile(
    r"^(?:"
    r"(?:这|本(?:方案|计划|提案|设计|阶段))?(?:是|为)?前瞻性(?:设计|实验计划|计划|方案|分配规则)(?:[，,、；;][^。]{0,45})?(?:而非|不是|不作|不构成)(?:任何)?(?:有效性主张|已执行结果|执行承诺)"
    r"|(?:本(?:计划|提案|方案|设计|阶段))?(?:不报告|不声称|未声称|尚未执行|尚未观察到|未执行|未观察到)(?:任何)?(?:已执行的|实验|数值|随机化)?(?:结果|实验|有效性主张|已执行|随机化)(?:[，,；;][^。]{0,45})?"
    r"|这些是前瞻性(?:分配|设计|评估)规则"
    r")[。.]?$"
)
_DENOISE_PROSE_SECTIONS = frozenset({
    "s2_problem_gap", "s3_hypothesis", "s4_methodology", "s5_experiments", "s6_analysis", "s7_resources",
})

_ANALYSIS_LABELS: dict[str, tuple[str, str]] = {
    "estimand": ("Primary Estimand", "核心估计量"),
    "metrics": ("Evaluation Metrics", "评估指标"),
    "aggregation": ("Aggregation & Unit of Analysis", "汇总方式与分析单元"),
    "uncertainty_method": ("Uncertainty & Confidence Intervals", "不确定性与置信区间方法"),
    "exclusion_rules": ("Data Exclusion Rules", "样本排除规则"),
    "missing_rule": ("Missing Data Handling", "缺失数据处理规则"),
    "tolerance": ("Equivalence / Calibration Tolerance", "容差与校准阈值"),
    "interpretation_rules": ("Interpretation Rules", "结果判读规则"),
}

_SECTION_DEFS: tuple[dict[str, str], ...] = (
    {"id": "s1_contract", "num": "§1", "en": "Research Contract & Scope Boundaries", "zh": "课题背景与研究问题契约"},
    {"id": "s2_problem_gap", "num": "§2", "en": "Literature Gap & Problem Formulation", "zh": "文献空白与问题界定"},
    {"id": "s3_hypothesis", "num": "§3", "en": "Core Scientific Hypothesis & Mechanism", "zh": "核心科学假说与创新机制"},
    {"id": "s4_methodology", "num": "§4", "en": "Methodology Steps & Grounded Claims", "zh": "方法论步骤与核心论断"},
    {"id": "s5_experiments", "num": "§5", "en": "Experimental Arms & Confound Controls", "zh": "实验对照臂与竞争性混淆排除"},
    {"id": "s6_analysis", "num": "§6", "en": "Statistical Plan, Metrics & Falsification", "zh": "统计分析计划与波普尔可证伪判据"},
    {"id": "s7_resources", "num": "§7", "en": "Compute Budget, Limitations & Prerequisites", "zh": "算力资源账本与已知边界前提"},
    {"id": "s8_references", "num": "§8", "en": "Numbered Bibliography & Verbatim Evidence Ledger", "zh": "编号参考文献与原文核验台账"},
)


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (list, tuple)):
        return "; ".join(_clean_text(x) for x in val if _clean_text(x))
    if isinstance(val, dict):
        return "; ".join(f"{k}: {_clean_text(v)}" for k, v in val.items() if _clean_text(v))
    return str(val).strip()


def _derive_concise_heading(text: str, *, fallback_prefix: str, index: int) -> str:
    """Extract a clean, non-placeholder short heading from the opening clause."""
    cleaned = _LEADING_STEP_PREFIX_RE.sub("", text.strip()).strip()
    if not cleaned:
        return f"{fallback_prefix} {index}"
    first_line = cleaned.splitlines()[0].strip()
    # Prefer first clause separated by em-dash, semicolon, or sentence end when concise
    for sep in (" — ", " – ", " - ", "; ", ". "):
        pos = first_line.find(sep)
        if 4 <= pos <= 72:
            cand = first_line[:pos].strip(" :;.,-—–")
            if cand and not _GENERIC_HEADING_RE.match(cand):
                return cand
    words = first_line.split()
    if len(words) <= 9 and len(first_line) <= 72:
        cand = first_line.rstrip(" :;.,-—–")
        if cand and not _GENERIC_HEADING_RE.match(cand):
            return cand
    picked: list[str] = []
    total = 0
    for word in words[:10]:
        if total + len(word) + (1 if picked else 0) > 62 and len(picked) >= 3:
            break
        picked.append(word)
        total += len(word) + 1
    cand = " ".join(picked).rstrip(" :;.,-—–([")
    # Balance any unclosed parenthesis
    if cand.count("(") > cand.count(")"):
        cand = cand.rsplit("(", 1)[0].rstrip(" :;.,-—–")
    if len(cand) >= 4 and not _GENERIC_HEADING_RE.match(cand):
        return cand + ("…" if len(cand) < len(first_line.rstrip(".")) else "")
    return f"{fallback_prefix} {index}"


def _split_named_entry(text: str, *, fallback_prefix: str, index: int) -> tuple[str, str]:
    """Split 'Arm Name: description...' or 'Title. description...' cleanly without rewriting."""
    s = text.strip()
    stripped = _LEADING_STEP_PREFIX_RE.sub("", s).strip() or s
    colon = stripped.find(":")
    if 2 <= colon <= 84 and "\n" not in stripped[:colon]:
        head = stripped[:colon].strip()
        body = stripped[colon + 1 :].strip()
        if ". " in head:
            # Avoid capturing an orphan word after a sentence period (e.g. '...confound. Proposed:')
            first_sent = head.split(". ", 1)[0].strip()
            rest_head = head.split(". ", 1)[1].strip()
            if 3 <= len(first_sent) <= 76 and not _GENERIC_HEADING_RE.match(first_sent):
                merged_body = f"{rest_head}: {body}".strip() if rest_head else body
                return first_sent, merged_body
        elif not _GENERIC_HEADING_RE.match(head):
            return head, body
    period = stripped.find(". ")
    if 3 <= period <= 76 and "\n" not in stripped[:period]:
        head = stripped[:period].strip()
        if not _GENERIC_HEADING_RE.match(head):
            return head, stripped[period + 2 :].strip()
    return _derive_concise_heading(stripped, fallback_prefix=fallback_prefix, index=index), s


def _content_tokens(text: str) -> set[str]:
    stripped = _EVIDENCE_ID_RE.sub(" ", text or "")
    stripped = _CITATION_BRACKET_RE.sub(" ", stripped)
    return {
        tok for tok in re.findall(r"[a-z0-9]{3,}", stripped.lower())
        if tok not in _DOSSIER_STOPWORDS
    }


def _strip_repeated_disclaimer_tail(text: str, *, seen_flag: list[bool], is_zh: bool = False) -> str:
    """Keep the first prospective non-execution disclosure, stripping identical citation-free boilerplate tails later."""
    cur = (text or "").strip()
    if not cur:
        return cur
    pattern = _ZH_DISCLAIMER_SENT_RE if is_zh else _EN_DISCLAIMER_SENT_RE
    min_prefix = 12 if is_zh else 24
    sep_re = re.compile(r"[。；;]\s*(?=\S)") if is_zh else re.compile(r"(?<=[.;])\s+")
    end_punct = "。" if is_zh else "."
    for _ in range(2):
        matches = list(sep_re.finditer(cur))
        if not matches:
            break
        split_at = matches[-1]
        head = cur[: split_at.start()].strip()
        tail = cur[split_at.end() :].strip()
        if len(head) < min_prefix or not tail:
            break
        if _CITATION_BRACKET_RE.search(tail) or _NUMERIC_TOKEN_RE.search(tail):
            break
        if not pattern.fullmatch(tail):
            break
        if not seen_flag[0]:
            seen_flag[0] = True
            break
        cur = head if head.endswith((".", "。", "!", "?", "！", "？")) else head + end_punct
    return cur


def _split_confound_entry(text: str, index: int) -> tuple[str, str]:
    """Split an alternative explanation into (Competing Hypothesis, Discrimination Control)."""
    s = text.strip()
    for sep in ("; discriminated by ", ": discriminated by ", " — discriminated by ", " - discriminated by ", "; ruled out by ", ": ruled out by "):
        pos = s.lower().find(sep)
        if pos > 8:
            return s[:pos].strip(), s[pos + len(sep) - len(sep.lstrip(";:—- ")) :].strip()
    colon = s.find(":")
    if 8 <= colon <= 140:
        return s[:colon].strip(), s[colon + 1 :].strip()
    return f"Alternative Explanation {index}", s


def _collect_all_evidence_ids(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        for match in _EVIDENCE_ID_RE.findall(obj):
            if match not in out:
                out.append(match)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k == "protocol":
                continue
            _collect_all_evidence_ids(v, out)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_all_evidence_ids(item, out)


def _fetch_evidence_records(conn, run_id: str, wanted_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch exact evidence + paper metadata for all cited IDs without truncation."""
    if not has_table(conn, "evidence"):
        return {}
    records: dict[str, dict[str, Any]] = {}
    prefix_url = "/api/runs/" + _url_quote(run_id, safe="")
    has_papers = has_table(conn, "papers")

    if wanted_ids:
        chunk_size = 200
        for start in range(0, len(wanted_ids), chunk_size):
            chunk = wanted_ids[start : start + chunk_size]
            marks = ",".join("?" for _ in chunk)
            sql = (
                "SELECT e.evidence_id,e.paper_id,e.section_id,e.kind,e.claim,e.quote,e.status,e.review_status"
                + (",p.title AS paper_title " if has_papers else ",NULL AS paper_title ")
                + "FROM evidence e "
                + ("LEFT JOIN papers p ON p.paper_id=e.paper_id " if has_papers else "")
                + f"WHERE e.evidence_id IN ({marks})"
            )
            for er in rows(conn, sql, tuple(chunk)):
                eid = er["evidence_id"]
                records[eid] = {
                    "evidence_id": eid,
                    "paper_id": er["paper_id"],
                    "paper_title": er["paper_title"] or er["paper_id"] or "Unknown Source",
                    "section_id": er["section_id"],
                    "claim": (er["claim"] or "").strip(),
                    "quote": (er["quote"] or "").strip(),
                    "status": er["review_status"] or er["status"] or "admitted",
                    "content_url": (
                        f"{prefix_url}/sources/{_url_quote(str(er['paper_id']), safe='')}/content"
                        if er["paper_id"]
                        else None
                    ),
                }
    return records


class _CitationTracker:
    """Deterministically maps raw evidence IDs to sequential academic numbers [1]..[N]."""

    def __init__(self, evidence_records: dict[str, dict[str, Any]]):
        self.evidence_records = evidence_records
        self.id_to_num: dict[str, int] = {}
        self.ordered_ids: list[str] = []

    def register(self, eid: str) -> int:
        if eid not in self.id_to_num:
            self.ordered_ids.append(eid)
            self.id_to_num[eid] = len(self.ordered_ids)
        return self.id_to_num[eid]

    def format_text(self, text: str, extra_evidence_ids: list[str] | None = None) -> tuple[str, list[int]]:
        """Replace inline ev-xxxx tokens with [k] while keeping all scientific prose verbatim."""
        if not text:
            return "", []
        seen_nums: list[int] = []

        def _note(eid: str) -> int:
            num = self.register(eid)
            if num not in seen_nums:
                seen_nums.append(num)
            return num

        def _replace_paren_group(match: re.Match[str]) -> str:
            eids = _EVIDENCE_ID_RE.findall(match.group(0))
            nums = []
            for eid in eids:
                n = _note(eid)
                if n not in nums:
                    nums.append(n)
            return "[" + ", ".join(str(n) for n in nums) + "]"

        out = _PAREN_EVIDENCE_GROUP_RE.sub(_replace_paren_group, text)

        def _replace_bare(match: re.Match[str]) -> str:
            n = _note(match.group(0))
            return f"[{n}]"

        out = _EVIDENCE_ID_RE.sub(_replace_bare, out)

        if extra_evidence_ids:
            appended = []
            for eid in extra_evidence_ids:
                if not isinstance(eid, str) or not eid.strip():
                    continue
                n = _note(eid.strip())
                if f"[{n}]" not in out and n not in appended:
                    appended.append(n)
            if appended:
                out = out.rstrip() + " " + "".join(f"[{n}]" for n in appended)
        return out, seen_nums


def _active_chain_for_dossier(research: dict[str, Any], state_snap: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    from .reader_and_quickstart import _active_chain
    return _active_chain(research, state_snap)


def _compute_chain_sha256(contract: dict[str, Any] | None, chain: dict[str, dict[str, Any] | None]) -> str:
    basis = {
        "schema": DOSSIER_SCHEMA,
        "topic_contract": (contract or {}).get("version_id"),
        "stages": {k: (v or {}).get("version_id") for k, v in chain.items()},
    }
    return hashlib.sha256(canonical(basis).encode("utf-8")).hexdigest()


def _workspace_hash(workspace_path: str | Path) -> str:
    return hashlib.sha256(str(Path(workspace_path).resolve()).encode("utf-8")).hexdigest()[:12]


def translation_cache_root(data_root: str | Path | None) -> Path | None:
    if data_root is None:
        return None
    return Path(data_root).resolve() / ".workbench" / "translation_cache"


def dossier_cache_dir(
    workspace_path: Path,
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> Path:
    ws = Path(workspace_path)
    if cache_root is not None:
        return Path(cache_root) / _workspace_hash(ws)
    if read_only or is_readonly_workspace(ws):
        return Path(tempfile.gettempdir()) / "edara-translation-cache" / _workspace_hash(ws)
    return ws / "deliveries"


def _legacy_dossier_cache_path(workspace_path: Path, chain_sha256: str) -> Path:
    return Path(workspace_path) / "deliveries" / f"human-dossier-{chain_sha256[:16]}.json"


def dossier_cache_path(
    workspace_path: Path,
    chain_sha256: str,
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> Path:
    return (
        dossier_cache_dir(workspace_path, cache_root=cache_root, read_only=read_only)
        / f"human-dossier-{chain_sha256[:16]}.json"
    )


def _iter_cache_candidates(
    workspace_path: Path,
    chain_sha256: str,
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> list[Path]:
    ws = Path(workspace_path)
    candidates: list[Path] = []
    if cache_root is not None:
        candidates.append(dossier_cache_path(ws, chain_sha256, cache_root=cache_root, read_only=read_only))
    if read_only or is_readonly_workspace(ws):
        temp_path = dossier_cache_path(ws, chain_sha256, cache_root=None, read_only=True)
        if temp_path not in candidates:
            candidates.append(temp_path)
    legacy = _legacy_dossier_cache_path(ws, chain_sha256)
    if legacy not in candidates:
        candidates.append(legacy)
    return candidates


def _load_cached_translation_with_path(
    workspace_path: Path | None,
    chain_sha256: str,
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> tuple[dict[str, Any], Path] | None:
    if workspace_path is None:
        return None
    for path in _iter_cache_candidates(
        workspace_path,
        chain_sha256,
        cache_root=cache_root,
        read_only=read_only,
    ):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and data.get("schema_version") == TRANSLATION_SCHEMA
                and data.get("chain_sha256") == chain_sha256
                and isinstance(data.get("translations"), dict)
            ):
                return data, path
        except Exception:
            continue
    return None


def load_cached_translation(
    workspace_path: Path | None,
    chain_sha256: str,
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> dict[str, Any] | None:
    found = _load_cached_translation_with_path(
        workspace_path,
        chain_sha256,
        cache_root=cache_root,
        read_only=read_only,
    )
    return found[0] if found is not None else None


def save_cached_translation(
    workspace_path: Path,
    payload: dict[str, Any],
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> Path:
    ws = Path(workspace_path)
    effective_ro = bool(read_only or is_readonly_workspace(ws))
    path = dossier_cache_path(
        ws,
        payload["chain_sha256"],
        cache_root=cache_root,
        read_only=effective_ro,
    )
    deliveries_dir = (ws / "deliveries").resolve()
    resolved_target = path.resolve()
    if (effective_ro or cache_root is not None) and (
        resolved_target == deliveries_dir or deliveries_dir in resolved_target.parents
    ):
        raise PermissionError(f"Refusing to write translation cache into workspace deliveries: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".human-dossier-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return path


def extract_citation_numbers(text: str) -> set[int]:
    nums: set[int] = set()
    for grp in _CITATION_BRACKET_RE.findall(text or ""):
        for piece in grp.split(","):
            piece = piece.strip()
            if piece.isdigit():
                nums.add(int(piece))
    return nums


def extract_numeric_anchors(text: str) -> list[str]:
    """Extract normalized numeric tokens outside [k] citation markers."""
    stripped = _CITATION_BRACKET_RE.sub(" ", text or "")
    anchors: list[str] = []
    for raw in _NUMERIC_TOKEN_RE.findall(stripped):
        norm = raw.replace(",", "")
        if norm not in anchors:
            anchors.append(norm)
    return anchors


def _decimal_equal_in_set(anchor: str, candidate_set: set[str]) -> bool:
    if anchor in candidate_set:
        return True
    try:
        target = Decimal(anchor)
    except InvalidOperation:
        return False
    for cand in candidate_set:
        try:
            if Decimal(cand) == target:
                return True
        except InvalidOperation:
            continue
    return False


def verify_bilingual_alignment(blocks: list[dict[str, Any]], translations: dict[str, str]) -> dict[str, Any]:
    """Deterministically verify 1:1 block alignment, [k] citation fidelity, and numeric anchor fidelity."""
    translatable = [b for b in blocks if b.get("translatable", True) and (b.get("en_text") or "").strip()]
    total_blocks = len(translatable)
    translated_blocks = 0
    cit_expected = 0
    cit_matched = 0
    num_expected = 0
    num_matched = 0
    failed_blocks: list[dict[str, Any]] = []

    for blk in translatable:
        bid = blk["block_id"]
        en_text = blk["en_text"]
        zh_text = translations.get(bid)
        block_issues: list[str] = []

        expected_cits = extract_citation_numbers(en_text)
        expected_nums = extract_numeric_anchors(en_text)
        cit_expected += len(expected_cits)
        num_expected += len(expected_nums)

        if not isinstance(zh_text, str) or not zh_text.strip():
            block_issues.append("missing_translation")
            failed_blocks.append(
                {
                    "block_id": bid,
                    "issues": block_issues,
                    "missing_citations": sorted(expected_cits),
                    "extra_citations": [],
                    "missing_numbers": expected_nums,
                }
            )
            continue

        translated_blocks += 1
        actual_cits = extract_citation_numbers(zh_text)
        missing_cits = sorted(expected_cits - actual_cits)
        extra_cits = sorted(actual_cits - expected_cits)
        cit_matched += len(expected_cits) - len(missing_cits)
        if missing_cits:
            block_issues.append("missing_citations")
        if extra_cits:
            block_issues.append("invented_citations")

        actual_nums = set(extract_numeric_anchors(zh_text))
        missing_nums = [n for n in expected_nums if not _decimal_equal_in_set(n, actual_nums)]
        num_matched += len(expected_nums) - len(missing_nums)
        if missing_nums:
            block_issues.append("missing_numeric_anchors")

        if len(en_text) >= 140 and len(zh_text.strip()) < max(24, int(len(en_text) * 0.16)):
            block_issues.append("possible_truncation")

        if block_issues:
            failed_blocks.append(
                {
                    "block_id": bid,
                    "issues": block_issues,
                    "missing_citations": missing_cits,
                    "extra_citations": extra_cits,
                    "missing_numbers": missing_nums,
                }
            )

    passed = (
        total_blocks > 0
        and translated_blocks == total_blocks
        and len(failed_blocks) == 0
    )
    return {
        "passed": passed,
        "total_blocks": total_blocks,
        "translated_blocks": translated_blocks,
        "citation_anchors_expected": cit_expected,
        "citation_anchors_matched": cit_matched,
        "numeric_anchors_expected": num_expected,
        "numeric_anchors_matched": num_matched,
        "failed_blocks": failed_blocks,
    }


def _table_columns(conn, table: str) -> set[str]:
    if not has_table(conn, table):
        return set()
    return {item[1] for item in conn.execute(f"PRAGMA table_info({table})")}


def _count_epistemic_tags(
    obj: Any,
    counts: dict[str, int],
    *,
    skip_keys: frozenset[str] = frozenset(),
) -> None:
    """Recursively count epistemic markers in strings without mutating inputs."""
    if isinstance(obj, str):
        if "[" not in obj:
            return
        counts["observed_data"] += len(_OBSERVED_RE.findall(obj))
        counts["cited_literature"] += len(_CITED_RE.findall(obj))
        counts["interpretation"] += len(_INTERPRETATION_RE.findall(obj))
        counts["unverified_external_feedback"] += len(_UNVERIFIED_EXTERNAL_RE.findall(obj))
        counts["method_proposal"] += len(_METHOD_PROPOSAL_RE.findall(obj))
        return
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if str(key) in skip_keys:
                continue
            _count_epistemic_tags(value, counts, skip_keys=skip_keys)
        return
    if isinstance(obj, (list, tuple, set)):
        for item in obj:
            _count_epistemic_tags(item, counts, skip_keys=skip_keys)


def _compute_epistemic_breakdown(
    conn,
    *,
    research: dict[str, Any],
    chain: dict[str, dict[str, Any] | None],
    state_snap: dict[str, Any],
    evidence_records: dict[str, dict[str, Any]],
    carried_limits: set[str] | list[str],
    protocol_appendix: list[dict[str, Any]],
) -> dict[str, Any]:
    """Strictly read-only in-memory computation of epistemic breakdown, novelty, outcome, and Tier A/B triggers."""
    counts: dict[str, int] = {
        "observed_data": 0,
        "cited_literature": 0,
        "interpretation": 0,
        "unverified_external_feedback": 0,
        "method_proposal": 0,
    }

    contract = research.get("topic_contract")
    if contract and isinstance(contract.get("payload"), Mapping):
        _count_epistemic_tags(contract["payload"], counts)

    idea_ver = chain.get("idea")
    method_ver = chain.get("method")
    prop_ver = chain.get("proposal")
    plan_ver = chain.get("experiment_plan")

    for stage_ver in (idea_ver, method_ver, prop_ver):
        if stage_ver and isinstance(stage_ver.get("payload"), Mapping):
            _count_epistemic_tags(stage_ver["payload"], counts)
    if plan_ver and isinstance(plan_ver.get("payload"), Mapping):
        _count_epistemic_tags(plan_ver["payload"], counts, skip_keys=frozenset({"protocol"}))
        for node in protocol_appendix:
            if isinstance(node, Mapping) and node.get("purpose"):
                _count_epistemic_tags(node["purpose"], counts)

    for lim in carried_limits:
        _count_epistemic_tags(lim, counts)
    for rec in evidence_records.values():
        if isinstance(rec, Mapping) and rec.get("claim"):
            _count_epistemic_tags(rec["claim"], counts)

    chain_vids = {
        v["version_id"]
        for v in (idea_ver, method_ver, prop_ver, plan_ver)
        if isinstance(v, Mapping) and v.get("version_id")
    }
    all_artifacts = research.get("artifacts") or []
    linked_assessments: list[dict[str, Any]] = []
    fallback_assessments: list[dict[str, Any]] = []
    for art in all_artifacts:
        if not isinstance(art, Mapping) or art.get("kind") not in {"result_assessment", "study_synthesis"}:
            continue
        fallback_assessments.append(dict(art))
        art_payload = art.get("payload") or {}
        deps = {
            d.get("version_id")
            for d in (art.get("dependencies") or ())
            if isinstance(d, Mapping) and d.get("version_id")
        }
        if (
            not chain_vids
            or art_payload.get("plan_version_id") in chain_vids
            or art_payload.get("proposal_version_id") in chain_vids
            or bool(deps & chain_vids)
        ):
            linked_assessments.append(dict(art))
    active_assessments = linked_assessments or fallback_assessments
    for art in active_assessments:
        if isinstance(art.get("payload"), Mapping):
            _count_epistemic_tags(art["payload"], counts)

    selected_round = state_snap.get("round_id")
    try:
        raw_triggers = tree_store.list_reopen_triggers(conn)
    except Exception:
        raw_triggers = []
    if selected_round:
        triggers = [
            t for t in raw_triggers
            if t.get("round_id") in {selected_round, "default", None, ""}
        ]
    else:
        triggers = raw_triggers

    tier_a_triggers: list[dict[str, Any]] = []
    tier_b_triggers: list[dict[str, Any]] = []
    seen_trigger_ids: set[str] = set()
    for trig in triggers:
        tid = str(trig.get("trigger_id") or "")
        if not tid:
            continue
        seen_trigger_ids.add(tid)
        t_payload = trig.get("payload") if isinstance(trig.get("payload"), Mapping) else {}
        t_summary = t_payload.get("summary") or ""
        t_reason = t_payload.get("reason") or ""
        _count_epistemic_tags(t_summary, counts)
        if t_reason and t_reason != t_summary:
            _count_epistemic_tags(t_reason, counts)
        if isinstance(t_payload.get("downstream_feedback"), Mapping):
            fb_map = dict(t_payload["downstream_feedback"])
            fb_sum = fb_map.get("summary")
            skip_fb = (
                frozenset({"summary"})
                if isinstance(fb_sum, str) and fb_sum and (fb_sum in str(t_summary) or fb_sum in str(t_reason))
                else frozenset()
            )
            _count_epistemic_tags(fb_map, counts, skip_keys=skip_fb)
        _count_epistemic_tags(
            t_payload,
            counts,
            skip_keys=frozenset(
                {
                    "summary",
                    "reason",
                    "downstream_feedback",
                    "handoff_sha256",
                    "source_version_id",
                    "resolved_target_version_id",
                }
            ),
        )

        emp_val = int(trig.get("empirically_validated") or 0)
        try:
            confirmed = True if emp_val == 1 else bool(tree_store.is_reopen_trigger_confirmed(conn, tid))
        except Exception:
            confirmed = emp_val == 1
        entry = {
            "trigger_id": tid,
            "trigger_kind": trig.get("trigger_kind"),
            "target_kind": trig.get("target_kind"),
            "target_version_id": trig.get("target_version_id"),
            "source_version_id": trig.get("source_version_id"),
            "failure_attribution": trig.get("failure_attribution"),
            "affected_fields": list(trig.get("affected_fields") or []),
            "empirically_validated": emp_val,
            "confirmed": confirmed,
            "actor": trig.get("actor"),
            "summary": str(t_summary or t_reason or ""),
            "created_at": trig.get("created_at"),
        }
        if emp_val == 1:
            tier_a_triggers.append(entry)
        else:
            tier_b_triggers.append(entry)

    feedback_receipts: list[dict[str, Any]] = []
    if has_table(conn, "research_commands"):
        try:
            cmd_rows = rows(
                conn,
                "SELECT result_json FROM research_commands WHERE kind='downstream_feedback_receipt' ORDER BY rowid ASC",
            )
        except Exception:
            cmd_rows = []
        for cmd in cmd_rows:
            try:
                rcpt = json.loads(cmd.get("result_json") or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(rcpt, Mapping):
                continue
            rcpt_round = rcpt.get("round_id")
            if selected_round and rcpt_round and rcpt_round not in {selected_round, "default"}:
                continue
            rcpt_dict = dict(rcpt)
            feedback_receipts.append(rcpt_dict)
            if rcpt_dict.get("trigger_id") and rcpt_dict["trigger_id"] in seen_trigger_ids:
                continue
            r_reason = rcpt_dict.get("reason") or ""
            r_summary = rcpt_dict.get("summary") or ""
            _count_epistemic_tags(r_reason, counts)
            if r_summary and r_summary != r_reason:
                _count_epistemic_tags(r_summary, counts)

    target_version = idea_ver or method_ver or prop_ver or plan_ver
    novelty_grounding: dict[str, Any] | None = None
    novelty_verified: bool | None = None
    if (
        isinstance(target_version, Mapping)
        and target_version.get("version_id")
        and target_version.get("lineage_id")
    ):
        try:
            novelty_grounding = design_oversight.novelty_grounding_status(conn, dict(target_version))
            if isinstance(novelty_grounding, Mapping) and "novelty_verified" in novelty_grounding:
                novelty_verified = bool(novelty_grounding["novelty_verified"])
        except Exception:
            novelty_grounding = None

    outcome_disposition: str | None = None
    for kind_name in ("study_synthesis", "result_assessment"):
        for art in reversed(active_assessments):
            if art.get("kind") != kind_name:
                continue
            disp = (art.get("payload") or {}).get("outcome_disposition")
            if isinstance(disp, str) and disp.strip():
                outcome_disposition = disp.strip()
                break
        if outcome_disposition:
            break

    if not outcome_disposition:
        for rcpt in reversed(feedback_receipts):
            disp = rcpt.get("outcome_disposition")
            if isinstance(disp, str) and disp.strip() and (rcpt.get("empirically_validated") or rcpt.get("tier") == "A"):
                outcome_disposition = disp.strip()
                break

    if not outcome_disposition and "result_json" in _table_columns(conn, "execution_state"):
        try:
            for erow in rows(conn, "SELECT result_json FROM execution_state WHERE result_json IS NOT NULL ORDER BY rowid DESC"):
                parsed = json.loads(erow.get("result_json") or "{}")
                if isinstance(parsed, Mapping) and isinstance(parsed.get("outcome_disposition"), str) and parsed["outcome_disposition"].strip():
                    outcome_disposition = parsed["outcome_disposition"].strip()
                    break
        except Exception:
            pass

    if not outcome_disposition and "score_metrics_json" in _table_columns(conn, "research_tree_checkpoints"):
        try:
            for ckrow in rows(conn, "SELECT score_metrics_json FROM research_tree_checkpoints ORDER BY rowid DESC"):
                sm = json.loads(ckrow.get("score_metrics_json") or "{}")
                if isinstance(sm, Mapping) and isinstance(sm.get("outcome_disposition"), str) and sm["outcome_disposition"].strip():
                    outcome_disposition = sm["outcome_disposition"].strip()
                    break
        except Exception:
            pass

    if not outcome_disposition:
        for trig in reversed(triggers):
            if int(trig.get("empirically_validated") or 0) != 1:
                continue
            t_payload = trig.get("payload") if isinstance(trig.get("payload"), Mapping) else {}
            disp = t_payload.get("outcome_disposition")
            if not disp and isinstance(t_payload.get("downstream_feedback"), Mapping):
                out_val = t_payload["downstream_feedback"].get("outcome")
                disp = _OUTCOME_TO_DISPOSITION.get(str(out_val or ""))
            if isinstance(disp, str) and disp.strip():
                outcome_disposition = disp.strip()
                break

    return {
        "counts": counts,
        "total_tagged": sum(counts.values()),
        "novelty_grounding": novelty_grounding,
        "novelty_verified": novelty_verified,
        "outcome_disposition": outcome_disposition,
        "tier_a_triggers": tier_a_triggers,
        "tier_b_triggers": tier_b_triggers,
    }


@scoped_read
def assemble_canonical_dossier(
    conn,
    *,
    run_id: str,
    state_snap: dict[str, Any],
    workspace_path: Path | None = None,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    """Deterministically assemble the 8-section canonical research dossier (zero LLM calls)."""
    service = ResearchService(conn)
    research = service.snapshot()
    contract = research.get("topic_contract")
    chain = _active_chain_for_dossier(research, state_snap)
    chain_sha256 = _compute_chain_sha256(contract, chain)

    idea_ver = chain.get("idea")
    method_ver = chain.get("method")
    prop_ver = chain.get("proposal")
    plan_ver = chain.get("experiment_plan")

    prop_payload = (prop_ver or {}).get("payload") or {}
    plan_payload = (plan_ver or {}).get("payload") or {}
    idea_payload = (idea_ver or {}).get("payload") or {}
    method_payload = (method_ver or {}).get("payload") or {}
    tc_payload = (contract or {}).get("payload") or {}

    # Gather all evidence IDs referenced in prose or explicitly attached to any stage in the chain
    discovered_eids: list[str] = []
    for stage_ver in (prop_ver, plan_ver, method_ver, idea_ver):
        if not stage_ver:
            continue
        _collect_all_evidence_ids(stage_ver.get("payload") or {}, discovered_eids)
        for ev_ref in stage_ver.get("evidence") or []:
            if isinstance(ev_ref, dict) and ev_ref.get("evidence_id") and ev_ref["evidence_id"] not in discovered_eids:
                discovered_eids.append(ev_ref["evidence_id"])

    evidence_records = _fetch_evidence_records(conn, run_id, discovered_eids)
    tracker = _CitationTracker(evidence_records)

    blocks: list[dict[str, Any]] = []
    seen_en_disclaimer = [False]

    def add_block(
        block_id: str,
        section_id: str,
        kind: str,
        raw_text: str,
        *,
        label_en: str = "",
        label_zh: str = "",
        extra_eids: list[str] | None = None,
        meta: dict[str, Any] | None = None,
        translatable: bool = True,
    ) -> dict[str, Any] | None:
        cleaned = _clean_text(raw_text)
        if not cleaned:
            return None
        formatted, cit_nums = tracker.format_text(cleaned, extra_evidence_ids=extra_eids)
        if section_id in _DENOISE_PROSE_SECTIONS:
            formatted = _strip_repeated_disclaimer_tail(formatted, seen_flag=seen_en_disclaimer, is_zh=False)
        blk = {
            "block_id": block_id,
            "section_id": section_id,
            "kind": kind,
            "label_en": label_en,
            "label_zh": label_zh,
            "en_text": formatted,
            "zh_text": None,
            "citations": cit_nums,
            "translatable": translatable,
            "meta": dict(meta or {}),
        }
        blocks.append(blk)
        return blk

    # Document Title (prefer reviewed Proposal title -> Idea title -> Topic Contract title)
    doc_title = (
        prop_payload.get("title")
        or idea_payload.get("title")
        or method_payload.get("title")
        or tc_payload.get("topic")
        or run_id
    )
    add_block("doc_title", "header", "title", doc_title, label_en="Title", label_zh="研究题目")

    # §1 Topic Contract & Scope Boundaries
    if tc_payload.get("topic"):
        add_block("s1_topic", "s1_contract", "paragraph", tc_payload["topic"], label_en="Topic Statement", label_zh="课题主旨")
    rqs = tc_payload.get("questions") or [
        {"rq_id": rid, "question": q}
        for rid, q in zip(tc_payload.get("rq_ids") or [], tc_payload.get("research_questions") or [])
    ]
    for i, rq in enumerate(rqs):
        if isinstance(rq, dict) and rq.get("question"):
            rq_id = str(rq.get("rq_id") or f"rq-{i + 1}")
            add_block(
                f"s1_rq_{i}",
                "s1_contract",
                "rq",
                rq["question"],
                label_en=rq_id,
                label_zh=rq_id,
                meta={"rq_id": rq_id},
            )
    for i, item in enumerate(tc_payload.get("user_constraints") or []):
        add_block(f"s1_constraint_{i}", "s1_contract", "constraint", item, label_en="Constraint", label_zh="约束条件")
    for i, item in enumerate((tc_payload.get("out_of_scope") or []) or (tc_payload.get("exclusion") or [])):
        add_block(f"s1_excl_{i}", "s1_contract", "exclusion", item, label_en="Out of Scope", label_zh="排除范围")

    # §2 Literature Gap & Problem Formulation
    if prop_payload.get("problem"):
        add_block("s2_problem", "s2_problem_gap", "paragraph", prop_payload["problem"], label_en="Problem Formulation", label_zh="核心问题界定")
    if prop_payload.get("gap"):
        add_block("s2_gap", "s2_problem_gap", "paragraph", prop_payload["gap"], label_en="Literature Gap", label_zh="文献空白与局限")
    if not prop_payload.get("problem") and not prop_payload.get("gap") and plan_payload.get("objective"):
        add_block("s2_objective", "s2_problem_gap", "paragraph", plan_payload["objective"], label_en="Research Objective", label_zh="研究目标")

    # §3 Core Scientific Hypothesis & Mechanism
    if prop_payload.get("idea"):
        add_block("s3_idea", "s3_hypothesis", "paragraph", prop_payload["idea"], label_en="Core Proposed Mechanism", label_zh="核心创新机制")
    elif idea_payload.get("mechanism"):
        add_block("s3_idea", "s3_hypothesis", "paragraph", idea_payload["mechanism"], label_en="Core Proposed Mechanism", label_zh="核心创新机制")
    if plan_payload.get("hypothesis"):
        add_block("s3_hypothesis", "s3_hypothesis", "paragraph", plan_payload["hypothesis"], label_en="Testable Hypothesis", label_zh="可检验科学假说")
    elif idea_payload.get("prediction"):
        add_block("s3_hypothesis", "s3_hypothesis", "paragraph", idea_payload["prediction"], label_en="Key Prediction", label_zh="关键预测")
    if plan_payload.get("objective") and (prop_payload.get("problem") or prop_payload.get("gap")):
        obj_raw = _clean_text(plan_payload["objective"])
        obj_tokens = _content_tokens(obj_raw)
        obj_eids = set(_EVIDENCE_ID_RE.findall(obj_raw))
        prior_raws = [
            _clean_text(x)
            for x in (
                prop_payload.get("problem"),
                prop_payload.get("gap"),
                prop_payload.get("idea") or idea_payload.get("mechanism"),
                plan_payload.get("hypothesis") or idea_payload.get("prediction"),
            )
            if _clean_text(x)
        ]
        prior_eids = {eid for txt in prior_raws for eid in _EVIDENCE_ID_RE.findall(txt)}
        prior_token_sets = [_content_tokens(txt) for txt in prior_raws]
        union_prior = set().union(*prior_token_sets) if prior_token_sets else set()
        max_jaccard = max(
            (len(obj_tokens & pts) / len(obj_tokens | pts) for pts in prior_token_sets if obj_tokens and pts),
            default=0.0,
        )
        containment = (len(obj_tokens & union_prior) / len(obj_tokens)) if obj_tokens else 0.0
        is_duplicate_obj = (
            len(obj_tokens) >= 10
            and obj_eids <= prior_eids
            and (max_jaccard >= 0.78 or containment >= 0.85)
        )
        if not is_duplicate_obj:
            add_block("s3_plan_objective", "s3_hypothesis", "paragraph", plan_payload["objective"], label_en="Experiment Plan Objective", label_zh="实验验证目标")

    # §4 Methodology Steps & Grounded Claims
    method_steps = prop_payload.get("method") or method_payload.get("steps") or []
    if isinstance(method_steps, str):
        method_steps = [method_steps]
    for i, step in enumerate(method_steps):
        step_str = _clean_text(step)
        if not step_str:
            continue
        title_part, body_part = _split_named_entry(step_str, fallback_prefix="Step", index=i + 1)
        add_block(
            f"s4_method_{i}",
            "s4_methodology",
            "method_step",
            step_str,
            label_en=f"Step {i + 1}: {title_part}",
            label_zh=f"步骤 {i + 1}",
            meta={"step_index": i + 1, "step_heading": title_part},
        )
    for i, claim in enumerate(prop_payload.get("claims") or []):
        if isinstance(claim, dict) and claim.get("text"):
            sec_tag = str(claim.get("section") or f"Claim {i + 1}")
            add_block(
                f"s4_claim_{i}",
                "s4_methodology",
                "claim",
                claim["text"],
                label_en=sec_tag,
                label_zh=sec_tag,
                extra_eids=list(claim.get("evidence_ids") or []),
                meta={"claim_section": sec_tag},
            )
    if not prop_payload.get("claims"):
        for i, v_item in enumerate(prop_payload.get("validation") or method_payload.get("validation") or []):
            add_block(f"s4_val_{i}", "s4_methodology", "list_item", v_item, label_en=f"Validation {i + 1}", label_zh=f"验证要点 {i + 1}")

    # §5 Experimental Arms & Confound Controls
    pilot_probe_summary: dict[str, Any] | None = None
    pilot_obj = plan_payload.get("pilot_probe")
    if isinstance(pilot_obj, Mapping):
        pilot_split = _clean_text(pilot_obj.get("pilot_split_id") or "")
        pilot_gpu = pilot_obj.get("pilot_gpu_hours")
        pilot_pct = pilot_obj.get("budget_share_pct")
        add_block(
            "s5_pilot_target",
            "s5_experiments",
            "pilot_probe",
            (
                f"Uncertainty target: {_clean_text(pilot_obj.get('uncertainty_target'))} | "
                f"VoI rationale: {_clean_text(pilot_obj.get('voi_rationale'))} | "
                f"Isolated split: {pilot_split} ({pilot_gpu} GPU-hours, {pilot_pct}% of budget)."
            ),
            label_en="Upfront Exploratory Pilot Probe (VoI Gate)",
            label_zh="前置探索性预实验门控（VoI 论证）",
            meta={"pilot_split_id": pilot_split, "pilot_gpu_hours": pilot_gpu, "budget_share_pct": pilot_pct},
        )
        add_block(
            "s5_pilot_gates",
            "s5_experiments",
            "pilot_probe",
            (
                f"Go -> Core Test: {_clean_text(pilot_obj.get('go_criterion'))} | "
                f"Pivot ({_clean_text(pilot_obj.get('pivot_target_kind') or 'method')}): {_clean_text(pilot_obj.get('pivot_criterion'))} | "
                f"Kill ({_clean_text(pilot_obj.get('kill_target_kind') or 'idea')}): {_clean_text(pilot_obj.get('kill_criterion'))}"
            ),
            label_en="Pilot Go / Pivot / Kill Decision Thresholds",
            label_zh="预实验 Go / Pivot / Kill 定量决策阈值",
        )
        pilot_probe_summary = dict(pilot_obj)

    tiers_obj = plan_payload.get("execution_tiers")
    core_cond_refs: tuple[str, ...] = ()
    ext_cond_refs: tuple[str, ...] = ()
    if isinstance(tiers_obj, Mapping):
        core_tier = tiers_obj.get("core_decisive_test")
        if isinstance(core_tier, Mapping):
            core_cond_refs = tuple(str(c) for c in (core_tier.get("condition_ids") or ()) if str(c).strip())
            add_block(
                "s5_tier_core",
                "s5_experiments",
                "tier_summary",
                f"{_clean_text(core_tier.get('objective_summary'))} (Compute: {core_tier.get('gpu_hours')} GPU-hours).",
                label_en="Tier 1: Core Decisive Test (Mandatory)",
                label_zh="第一层：核心决定性检验（必跑）",
                meta={"tier": "core", "gpu_hours": core_tier.get("gpu_hours")},
            )
        ext_tier = tiers_obj.get("extended_ablations")
        if isinstance(ext_tier, Mapping):
            ext_cond_refs = tuple(str(c) for c in (ext_tier.get("condition_ids") or ()) if str(c).strip())
            add_block(
                "s5_tier_extended",
                "s5_experiments",
                "tier_summary",
                f"Conditional trigger: {_clean_text(ext_tier.get('trigger_condition'))} (Compute: {ext_tier.get('gpu_hours')} GPU-hours).",
                label_en="Tier 2: Optional Extended Ablations (Conditional)",
                label_zh="第二层：可选扩展消融（核心成立后触发）",
                meta={"tier": "extended", "gpu_hours": ext_tier.get("gpu_hours")},
            )

    def _arm_tier_tag(cond_text: str) -> str | None:
        low = cond_text.lower()
        for ref in core_cond_refs:
            r = ref.strip().lower()
            if r and (r == low or r in low or low.startswith(r)):
                return "core"
        for ref in ext_cond_refs:
            r = ref.strip().lower()
            if r and (r == low or r in low or low.startswith(r)):
                return "extended"
        return None

    for i, cond in enumerate(plan_payload.get("conditions") or []):
        cond_str = _clean_text(cond)
        if not cond_str:
            continue
        arm_name, arm_desc = _split_named_entry(cond_str, fallback_prefix="Arm", index=i + 1)
        tier_tag = _arm_tier_tag(cond_str)
        add_block(
            f"s5_arm_{i}",
            "s5_experiments",
            "condition",
            arm_desc or cond_str,
            label_en=arm_name,
            label_zh=f"实验臂 {i + 1} · {arm_name}",
            meta={"arm_index": i + 1, "arm_name": arm_name, **({"tier": tier_tag} if tier_tag else {})},
        )
    for i, alt in enumerate(plan_payload.get("alternative_explanations") or []):
        alt_str = _clean_text(alt)
        if not alt_str:
            continue
        hyp_part, ctrl_part = _split_confound_entry(alt_str, i + 1)
        add_block(
            f"s5_confound_{i}",
            "s5_experiments",
            "confound",
            alt_str,
            label_en=hyp_part,
            label_zh=f"混淆排除 {i + 1}",
            meta={"confound_index": i + 1, "competing_hypothesis": hyp_part, "discrimination": ctrl_part},
        )
    if not plan_payload.get("conditions") and isinstance(idea_payload.get("experiment"), dict):
        add_block(
            "s5_idea_exp",
            "s5_experiments",
            "paragraph",
            _clean_text(idea_payload["experiment"]),
            label_en="Proposed Minimal Experiment",
            label_zh="最小验证实验构想",
        )

    # §6 Statistical Plan, Metrics & Popperian Falsification
    if plan_payload.get("falsification"):
        add_block("s6_falsification", "s6_analysis", "falsifier", plan_payload["falsification"], label_en="Popperian Falsification Criterion", label_zh="波普尔可证伪判据")
    elif idea_payload.get("falsifier"):
        add_block("s6_falsification", "s6_analysis", "falsifier", idea_payload["falsifier"], label_en="Popperian Falsification Criterion", label_zh="波普尔可证伪判据")

    analysis_obj = plan_payload.get("analysis")
    if isinstance(analysis_obj, dict):
        ordered_keys = list(_ANALYSIS_LABELS.keys()) + [k for k in analysis_obj.keys() if k not in _ANALYSIS_LABELS]
        for key in ordered_keys:
            if key not in analysis_obj or analysis_obj[key] in (None, "", [], {}):
                continue
            en_lbl, zh_lbl = _ANALYSIS_LABELS.get(key, (key.replace("_", " ").title(), key))
            add_block(
                f"s6_analysis_{key}",
                "s6_analysis",
                "analysis_param",
                analysis_obj[key],
                label_en=en_lbl,
                label_zh=zh_lbl,
                meta={"analysis_key": key},
            )
    for field_key, (en_lbl, zh_lbl) in (
        ("sampling_plan", ("Sampling & Benchmark Plan", "基准与抽样方案")),
        ("sample_size_rationale", ("Sample Size Rationale", "样本量与统计功效依据")),
        ("randomization", ("Randomization & Ordering", "随机化与排序策略")),
        ("validation_independence", ("Validation Independence", "评估独立性保障")),
    ):
        if plan_payload.get(field_key):
            add_block(f"s6_{field_key}", "s6_analysis", "design_detail", plan_payload[field_key], label_en=en_lbl, label_zh=zh_lbl)
    if plan_payload.get("seeds") or plan_payload.get("units") or plan_payload.get("independent_unit"):
        spec_parts = []
        if plan_payload.get("seeds"):
            spec_parts.append(f"Seeds: {plan_payload['seeds']}")
        if plan_payload.get("independent_unit"):
            spec_parts.append(f"Independent unit: {plan_payload['independent_unit']}")
        if plan_payload.get("units"):
            spec_parts.append("Units: " + "; ".join(str(u) for u in plan_payload["units"]))
        add_block("s6_units_seeds", "s6_analysis", "design_detail", " | ".join(spec_parts), label_en="Seeds & Experimental Units", label_zh="随机种子与实验单元")

    for i, rule in enumerate(plan_payload.get("decision_rules") or []):
        rule_str = _clean_text(rule)
        if not rule_str:
            continue
        r_name, _ = _split_named_entry(rule_str, fallback_prefix="Rule", index=i + 1)
        add_block(f"s6_rule_{i}", "s6_analysis", "decision_rule", rule_str, label_en=r_name, label_zh=f"决策规则 {i + 1}")
    for i, stop in enumerate(plan_payload.get("stop_conditions") or []):
        add_block(f"s6_stop_{i}", "s6_analysis", "stop_condition", stop, label_en=f"Stop Condition {i + 1}", label_zh=f"中止条件 {i + 1}")

    # §7 Compute Budget, Limitations & Prerequisites
    tiered_budget_rows: list[dict[str, Any]] = []
    if isinstance(pilot_obj, Mapping) or isinstance(tiers_obj, Mapping):
        if isinstance(pilot_obj, Mapping):
            tiered_budget_rows.append({
                "phase_en": "Pilot Probe (Optional Gate)",
                "phase_zh": "前置探索性预实验",
                "split_id": str(pilot_obj.get("pilot_split_id") or ""),
                "gpu_hours": pilot_obj.get("pilot_gpu_hours"),
                "note": f"<= {pilot_obj.get('budget_share_pct')}% cap; isolated split",
            })
        if isinstance(tiers_obj, Mapping) and isinstance(tiers_obj.get("core_decisive_test"), Mapping):
            ct = tiers_obj["core_decisive_test"]
            tiered_budget_rows.append({
                "phase_en": "Core Decisive Test (Mandatory)",
                "phase_zh": "核心决定性主验证",
                "split_id": str(plan_payload.get("dataset_split_id") or "default"),
                "gpu_hours": ct.get("gpu_hours"),
                "note": "Primary falsification & confound test",
            })
        if isinstance(tiers_obj, Mapping) and isinstance(tiers_obj.get("extended_ablations"), Mapping):
            et = tiers_obj["extended_ablations"]
            tiered_budget_rows.append({
                "phase_en": "Extended Ablations (Conditional)",
                "phase_zh": "条件触发扩展消融",
                "split_id": str(plan_payload.get("dataset_split_id") or "default"),
                "gpu_hours": et.get("gpu_hours"),
                "note": "Executed only if Core Decisive Test passes",
            })
        if tiered_budget_rows:
            ledger_summary = " + ".join(
                f"{row_t['phase_en']}: {row_t['gpu_hours']} GPU-hours ({row_t['split_id']})"
                for row_t in tiered_budget_rows
            )
            add_block(
                "s7_tiered_budget",
                "s7_resources",
                "tiered_budget",
                ledger_summary,
                label_en="Three-Tier Compute Budget Ledger",
                label_zh="三段式算力预算账本",
            )

    resource_rows: list[dict[str, Any]] = []
    res_req = plan_payload.get("resource_requirements")
    if isinstance(res_req, dict):
        for category in ("compute", "access", "model_api"):
            for i, item in enumerate(res_req.get(category) or []):
                if not isinstance(item, dict):
                    continue
                need_id = str(item.get("need_id") or f"{category}-{i + 1}")
                minimum = item.get("minimum") or {}
                spec_str = ", ".join(f"{k}={v}" for k, v in minimum.items()) if isinstance(minimum, dict) else _clean_text(minimum)
                reason_str = _clean_text(item.get("reason") or "")
                blk = add_block(
                    f"s7_res_{category}_{i}",
                    "s7_resources",
                    "resource_reason",
                    reason_str or spec_str or need_id,
                    label_en=f"{category.upper()}: {need_id}",
                    label_zh=f"{category.upper()} · {need_id}",
                    meta={"category": category, "need_id": need_id, "count": item.get("count"), "spec": spec_str},
                )
                resource_rows.append(
                    {
                        "block_id": blk["block_id"] if blk else None,
                        "category": category,
                        "need_id": need_id,
                        "count": item.get("count"),
                        "spec": spec_str,
                        "estimated_cost_microusd": item.get("estimated_cost_microusd"),
                    }
                )

    for i, lim in enumerate(plan_payload.get("limitations") or []):
        add_block(f"s7_lim_{i}", "s7_resources", "limitation", lim, label_en=f"Limitation {i + 1}", label_zh=f"已知边界 {i + 1}")
    for i, risk in enumerate(prop_payload.get("risks") or []):
        add_block(f"s7_risk_{i}", "s7_resources", "risk", risk, label_en=f"Risk {i + 1}", label_zh=f"主要风险 {i + 1}")
    for i, unk in enumerate(prop_payload.get("unknowns") or []):
        add_block(f"s7_unk_{i}", "s7_resources", "unknown", unk, label_en=f"Open Unknown {i + 1}", label_zh=f"待核验未知项 {i + 1}")

    # Collect deduplicated carried_limits across the highest eligible stages
    seen_limits: set[str] = set()
    limit_idx = 0
    for stage_key in ("experiment_plan", "proposal", "method", "idea"):
        ver = chain.get(stage_key)
        if not ver:
            continue
        elig = ver.get("eligibility") or service.eligibility(ver["version_id"])
        for cl in elig.get("carried_limits") or []:
            cl_text = cl.get("text") if isinstance(cl, dict) else _clean_text(cl)
            if not cl_text or cl_text in seen_limits:
                continue
            seen_limits.add(cl_text)
            add_block(
                f"s7_carried_{limit_idx}",
                "s7_resources",
                "carried_limit",
                cl_text,
                label_en=f"Carried Verification Prerequisite ({stage_key})",
                label_zh=f"评审保留前提（{stage_key}）",
            )
            limit_idx += 1

    # Register any bound evidence IDs that were not mentioned inline so bibliography is 100% complete
    for eid in discovered_eids:
        if eid in evidence_records:
            tracker.register(eid)

    # §8 Numbered Bibliography & Verbatim Evidence Ledger
    references: list[dict[str, Any]] = []
    for eid in tracker.ordered_ids:
        num = tracker.id_to_num[eid]
        rec = evidence_records.get(eid) or {
            "evidence_id": eid,
            "paper_id": None,
            "paper_title": eid,
            "section_id": None,
            "claim": "",
            "quote": "",
            "status": "referenced",
            "content_url": None,
        }
        claim_blk = None
        if rec.get("claim"):
            claim_blk = add_block(
                f"s8_ref_claim_{num}",
                "s8_references",
                "reference_claim",
                rec["claim"],
                label_en=f"[{num}] {rec['paper_title']}",
                label_zh=f"[{num}] {rec['paper_title']}",
                meta={"ref_num": num, "evidence_id": eid},
            )
        references.append(
            {
                "num": num,
                "evidence_id": eid,
                "paper_id": rec.get("paper_id"),
                "paper_title": rec.get("paper_title") or eid,
                "section_id": rec.get("section_id"),
                "claim_block_id": claim_blk["block_id"] if claim_blk else None,
                "claim": rec.get("claim") or "",
                "quote": rec.get("quote") or "",
                "status": rec.get("status") or "admitted",
                "content_url": rec.get("content_url"),
            }
        )

    # Technical Appendix: Stripped machine DAG protocol summary (prompts isolated out of prose!)
    protocol_appendix: list[dict[str, Any]] = []
    for node in plan_payload.get("protocol") or []:
        if not isinstance(node, dict):
            continue
        purpose_txt = _clean_text(node.get("purpose") or "")
        prompt_len = len(str(node.get("system") or "")) + len(str(node.get("user") or ""))
        spec_len = max(0, len(json.dumps(node, ensure_ascii=False)) - len(purpose_txt))
        protocol_appendix.append(
            {
                "node_id": str(node.get("node_id") or ""),
                "kind": str(node.get("kind") or ""),
                "purpose": purpose_txt,
                "dependencies": list(node.get("dependencies") or []),
                "max_calls": node.get("max_calls"),
                "prompt_chars_stripped": max(prompt_len, spec_len),
            }
        )

    # Stage provenance summary
    stage_summary: dict[str, Any] = {}
    for stage_key in ("idea", "method", "proposal", "experiment_plan"):
        ver = chain.get(stage_key)
        if not ver:
            continue
        elig = ver.get("eligibility") or service.eligibility(ver["version_id"])
        stage_summary[stage_key] = {
            "version_id": ver["version_id"],
            "revision_number": ver.get("revision_number", 1),
            "qualification": elig.get("qualification", "pending"),
            "review_completed": bool(elig.get("review_completed")),
            **({"panel_degradation": elig["panel_degradation"]} if elig.get("panel_degradation") else {}),
            **({"panel_resilience": elig["panel_resilience"]} if elig.get("panel_resilience") else {}),
        }

    paper_count = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] if has_table(conn, "papers") else 0
    admitted_ev_count = (
        conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0]
        if has_table(conn, "evidence")
        else 0
    )

    # Merge cached 1:1 translation sidecar if available (strictly read-only!)
    found_cache = _load_cached_translation_with_path(
        workspace_path,
        chain_sha256,
        cache_root=cache_root,
        read_only=read_only,
    )
    cached = found_cache[0] if found_cache is not None else None
    loaded_cache_path = found_cache[1] if found_cache is not None else None
    translations_map: dict[str, str] = (cached or {}).get("translations") or {}
    if translations_map:
        cleaned_translations: dict[str, str] = {}
        seen_zh_disclaimer = [False]
        for blk in blocks:
            bid = blk["block_id"]
            if bid in translations_map:
                zh_val = translations_map[bid]
                if isinstance(zh_val, str) and blk["section_id"] in _DENOISE_PROSE_SECTIONS:
                    zh_val = _strip_repeated_disclaimer_tail(zh_val, seen_flag=seen_zh_disclaimer, is_zh=True)
                blk["zh_text"] = zh_val
                cleaned_translations[bid] = zh_val
        alignment_audit = verify_bilingual_alignment(blocks, cleaned_translations)
        translation_meta = {
            "available": True,
            "model": cached.get("model"),
            "translated_at": cached.get("translated_at"),
            "cache_file": str(loaded_cache_path) if loaded_cache_path else None,
        }
    else:
        alignment_audit = {
            "passed": False,
            "total_blocks": sum(1 for b in blocks if b.get("translatable", True) and b.get("en_text")),
            "translated_blocks": 0,
            "citation_anchors_expected": sum(len(extract_citation_numbers(b["en_text"])) for b in blocks),
            "citation_anchors_matched": 0,
            "numeric_anchors_expected": sum(len(extract_numeric_anchors(b["en_text"])) for b in blocks),
            "numeric_anchors_matched": 0,
            "failed_blocks": [],
        }
        translation_meta = {"available": False, "model": None, "translated_at": None, "cache_file": None}

    epistemic_breakdown = _compute_epistemic_breakdown(
        conn,
        research=research,
        chain=chain,
        state_snap=state_snap,
        evidence_records=evidence_records,
        carried_limits=seen_limits,
        protocol_appendix=protocol_appendix,
    )

    return {
        "schema_version": DOSSIER_SCHEMA,
        "run_id": run_id,
        "round_id": state_snap.get("round_id"),
        "chain_sha256": chain_sha256,
        "title_en": doc_title,
        "title_zh": translations_map.get("doc_title"),
        "topic_title": tc_payload.get("topic") or doc_title,
        "paper_count": paper_count,
        "admitted_evidence_count": admitted_ev_count,
        "stages": stage_summary,
        "sections": list(_SECTION_DEFS),
        "blocks": blocks,
        "resource_rows": resource_rows,
        "tiered_budget_rows": tiered_budget_rows,
        **({"pilot_probe_summary": pilot_probe_summary} if pilot_probe_summary is not None else {}),
        "references": references,
        "protocol_appendix": protocol_appendix,
        "translation": translation_meta,
        "alignment_audit": alignment_audit,
        "epistemic_breakdown": epistemic_breakdown,
    }


def _call_openai_json(
    profile: dict[str, Any],
    *,
    system_prompt: str,
    user_payload: dict[str, Any],
    timeout: int = 120,
) -> dict[str, Any]:
    """Minimal zero-dependency OpenAI-compatible JSON call for read-only Layer B translation."""
    base_url = str(profile["base_url"]).rstrip("/")
    cred_env = str(profile.get("credential_env") or "")
    from ..providers.credentials import resolve_credential
    from ..providers.live import omits_custom_temperature, output_token_param_name
    api_key = profile.get("api_key") or (resolve_credential(cred_env) or "" if cred_env else "")
    if not api_key:
        raise RuntimeError(f"Missing API key in environment variable {cred_env or '<unset>'}")
    params = dict(profile.get("parameters") or {})
    token_param = output_token_param_name(str(profile["model"]))
    raw_limit = params.get(token_param) or params.get("max_tokens") or 8192
    body: dict[str, Any] = {
        "model": profile["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        token_param: min(int(raw_limit), 16384),
        "response_format": {"type": "json_object"},
    }
    if not omits_custom_temperature(str(profile["model"])):
        body["temperature"] = params.get("temperature", 0)
    if "thinking" in params:
        body["thinking"] = params["thinking"]
    if "reasoning_effort" in params:
        body["reasoning_effort"] = params["reasoning_effort"]
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace").strip()[:300]
        except Exception:
            detail = ""
        raise RuntimeError(
            f"HTTP {exc.code} {exc.reason}: {detail}" if detail else f"HTTP {exc.code} {exc.reason}"
        ) from exc
    content = (((raw.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    while content[:7].casefold() == "<think>":
        end_idx = content.casefold().find("</think>", 7)
        if end_idx == -1:
            break
        content = content[end_idx + len("</think>") :].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise ValueError("Translation endpoint did not return a JSON object")
    return parsed


_TRANSLATE_SYSTEM_PROMPT = """You are a strict 1:1 academic Chinese translator for peer-reviewed scientific proposals and experiment plans.
Rules (NON-NEGOTIABLE):
1. Translate EVERY block_id in the input JSON 1:1 into clear, natural, publication-grade Simplified Chinese.
2. ZERO SEMANTIC DRIFT: Do NOT summarize, omit clauses, merge blocks, add new claims, or alter scientific meaning.
3. PRESERVE ALL CITATIONS VERBATIM: Every bracketed citation marker such as [1], [2, 5] in the English block MUST appear with the EXACT same numbers in the Chinese block. Do not invent or drop any [k].
4. PRESERVE ALL NUMERIC ANCHORS VERBATIM: Keep EVERY Arabic numeral, decimal, percentage, threshold, seed, count, and unit as Arabic digits (e.g., 200 GPU-hours, 40 GB, 2-bit, >= 0.70, 10,000, 3 个随机种子, -2 到 +2). NEVER convert Arabic numbers to Chinese characters (never write 一万, 两个, 百分之七十).
5. Preserve technical identifiers, benchmark names, model names, Greek/math symbols, and variable names accurately (e.g., DormantEscrow, SCBench, DINO-WM, MPC-CEM, E_A, E_R, R^2, k_r=32).
6. Return ONLY a JSON object of the exact form: {"translations": {"<block_id>": "<faithful_zh_text>", ...}}."""


def default_translation_profiles() -> list[dict[str, Any]]:
    """Resolve all available fast OpenAI-compatible profiles from scoped credentials or environment for Layer B."""
    from ..providers.credentials import credential_configured

    profiles: list[dict[str, Any]] = []
    if credential_configured("AUTODL_API_KEY"):
        profiles.append(
            {
                "model": "GLM-5.3-flash",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "parameters": {
                    "temperature": 0.1,
                    "max_tokens": 16384,
                    "reasoning_effort": "none",
                    "thinking": {"type": "disabled"},
                },
            }
        )
    if credential_configured("DASHSCOPE_API_KEY"):
        profiles.append(
            {
                "model": "qwen-plus",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "parameters": {"temperature": 0, "max_tokens": 16384},
            }
        )
    if credential_configured("SILICONFLOW_API_KEY"):
        profiles.append(
            {
                "model": "Qwen/Qwen2.5-72B-Instruct",
                "base_url": "https://api.siliconflow.cn/v1",
                "credential_env": "SILICONFLOW_API_KEY",
                "parameters": {"temperature": 0, "max_tokens": 16384},
            }
        )
    if credential_configured("OPENROUTER_API_KEY"):
        profiles.append(
            {
                "model": "openai/gpt-4o-mini",
                "base_url": "https://openrouter.ai/api/v1",
                "credential_env": "OPENROUTER_API_KEY",
                "parameters": {"temperature": 0, "max_tokens": 16384},
            }
        )
    if credential_configured("DEEPSEEK_API_KEY"):
        profiles.append(
            {
                "model": "deepseek-chat",
                "base_url": "https://api.deepseek.com/v1",
                "credential_env": "DEEPSEEK_API_KEY",
                "parameters": {"temperature": 0, "max_tokens": 8192},
            }
        )
    if credential_configured("OPENAI_API_KEY"):
        profiles.append(
            {
                "model": "gpt-4o-mini",
                "base_url": "https://api.openai.com/v1",
                "credential_env": "OPENAI_API_KEY",
                "parameters": {"temperature": 0, "max_tokens": 16384},
            }
        )
    return profiles


def default_translation_profile() -> dict[str, Any] | None:
    """Resolve the primary available fast OpenAI-compatible profile from environment variables for Layer B."""
    profiles = default_translation_profiles()
    return profiles[0] if profiles else None


def translate_dossier_blocks(
    dossier: dict[str, Any],
    *,
    profile: dict[str, Any],
    workspace_path: Path | None = None,
    batch_size: int = 12,
    caller=None,
    cache_root: Path | None = None,
    read_only: bool = False,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Translate canonical blocks 1:1 into Chinese, verify zero-drift alignment, retry drifted blocks once, and cache."""
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    call_fn = caller or _call_openai_json
    blocks = dossier.get("blocks") or []
    translatable = [b for b in blocks if b.get("translatable", True) and (b.get("en_text") or "").strip()]
    translations: dict[str, str] = {}

    chunks = [translatable[start : start + batch_size] for start in range(0, len(translatable), batch_size)]

    def _translate_chunk(chunk: list[dict[str, Any]]) -> dict[str, str]:
        req_payload = {
            "blocks": [{"block_id": b["block_id"], "en_text": b["en_text"]} for b in chunk]
        }
        resp = call_fn(profile, system_prompt=_TRANSLATE_SYSTEM_PROMPT, user_payload=req_payload)
        raw_map = resp.get("translations") if isinstance(resp.get("translations"), dict) else resp
        out: dict[str, str] = {}
        for b in chunk:
            val = raw_map.get(b["block_id"])
            if isinstance(val, str) and val.strip():
                out[b["block_id"]] = val.strip()
        return out

    if chunks:
        # Run chunk 0 first so broken/unfunded providers fail fast in 1 request before fanning out.
        translations.update(_translate_chunk(chunks[0]))
        remaining = chunks[1:]
        if remaining:
            workers = min(max(1, int(max_workers)), len(remaining)) if caller is None else 1
            if workers > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(copy_context().run, _translate_chunk, chunk) for chunk in remaining]
                    for fut in futures:
                        translations.update(fut.result())
            else:
                for chunk in remaining:
                    translations.update(_translate_chunk(chunk))

    audit = verify_bilingual_alignment(blocks, translations)
    if audit["failed_blocks"]:
        by_id = {b["block_id"]: b for b in translatable}
        retry_items = []
        for fb in audit["failed_blocks"]:
            bid = fb["block_id"]
            if bid in by_id:
                retry_items.append(
                    {
                        "block_id": bid,
                        "en_text": by_id[bid]["en_text"],
                        "previous_zh": translations.get(bid, ""),
                        "required_citations": [f"[{n}]" for n in fb.get("missing_citations") or []],
                        "forbidden_extra_citations": [f"[{n}]" for n in fb.get("extra_citations") or []],
                        "required_numeric_anchors": fb.get("missing_numbers") or [],
                        "issues": fb.get("issues") or [],
                    }
                )
        for start in range(0, len(retry_items), 8):
            chunk = retry_items[start : start + 8]
            repair_prompt = (
                _TRANSLATE_SYSTEM_PROMPT
                + "\nREPAIR MODE: Fix ONLY the listed alignment issues for each block. Ensure every item in "
                "required_citations and required_numeric_anchors appears verbatim in your Chinese translation, "
                "remove any forbidden_extra_citations, and do not truncate."
            )
            resp = call_fn(profile, system_prompt=repair_prompt, user_payload={"repair_blocks": chunk})
            raw_map = resp.get("translations") if isinstance(resp.get("translations"), dict) else resp
            for item in chunk:
                val = raw_map.get(item["block_id"])
                if isinstance(val, str) and val.strip():
                    translations[item["block_id"]] = val.strip()
        audit = verify_bilingual_alignment(blocks, translations)

    # Apply to dossier copy in-place
    for blk in blocks:
        if blk["block_id"] in translations:
            blk["zh_text"] = translations[blk["block_id"]]
    dossier["title_zh"] = translations.get("doc_title")
    dossier["alignment_audit"] = audit
    translated_at = now()
    cache_payload = {
        "schema_version": TRANSLATION_SCHEMA,
        "chain_sha256": dossier["chain_sha256"],
        "run_id": dossier["run_id"],
        "model": profile.get("model"),
        "translated_at": translated_at,
        "translations": translations,
        "alignment_audit": audit,
    }
    cache_file = None
    if workspace_path is not None:
        saved = save_cached_translation(
            workspace_path,
            cache_payload,
            cache_root=cache_root,
            read_only=read_only,
        )
        cache_file = str(saved)
    dossier["translation"] = {
        "available": True,
        "model": profile.get("model"),
        "translated_at": translated_at,
        "cache_file": cache_file,
    }
    return dossier


def _fmt_block_md(blk: dict[str, Any], lang: Literal["bilingual", "zh", "en"]) -> str:
    en_txt = blk.get("en_text") or ""
    zh_txt = blk.get("zh_text") or ""
    if lang == "en" or not zh_txt:
        return en_txt
    if lang == "zh":
        return zh_txt
    return f"{zh_txt}\n\n> **Original (EN)**: {en_txt}"


def _esc_md_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", "<br>")


def _fmt_cell_md(blk: dict[str, Any], lang: Literal["bilingual", "zh", "en"]) -> str:
    en_txt = blk.get("en_text") or ""
    zh_txt = blk.get("zh_text") or ""
    if lang == "en" or not zh_txt:
        return _esc_md_cell(en_txt)
    if lang == "zh":
        return _esc_md_cell(zh_txt)
    return _esc_md_cell(zh_txt) + "<br><br>*(EN)* " + _esc_md_cell(en_txt)


def _render_epistemic_markdown(eb: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(eb, Mapping):
        return []
    counts = eb.get("counts") if isinstance(eb.get("counts"), Mapping) else {}
    total = int(eb.get("total_tagged") or sum(int(v or 0) for v in counts.values()))
    tag_specs = [
        ("observed_data", "[OBSERVED_DATA]"),
        ("cited_literature", "[CITED_LITERATURE]"),
        ("interpretation", "[INTERPRETATION]"),
        ("unverified_external_feedback", "[UNVERIFIED_EXTERNAL_FEEDBACK]"),
    ]
    if int(counts.get("method_proposal") or 0) > 0:
        tag_specs.append(("method_proposal", "[METHOD_PROPOSAL]"))

    parts = []
    for key, label in tag_specs:
        cnt = int(counts.get(key) or 0)
        pct = (cnt * 100.0 / total) if total > 0 else 0.0
        parts.append(f"`{label}`: `{cnt}` ({pct:.1f}%)")
    out: list[str] = [
        f"- **认识论标签分布 (Epistemic Breakdown · total={total})**: " + " · ".join(parts)
    ]

    novelty_verified = eb.get("novelty_verified")
    ng = eb.get("novelty_grounding") if isinstance(eb.get("novelty_grounding"), Mapping) else {}
    ng_status = str(ng.get("status") or ("VERIFIED_NOVEL" if novelty_verified else "UNVERIFIED"))
    if novelty_verified is False:
        out.append(
            f"- **⚠ 新颖性警示 (Novelty Warning)**: 新颖性未验证 (UNVERIFIED) · `{ng_status}`"
        )
    elif novelty_verified is True:
        out.append(
            f"- **✓ 新颖性核验 (Novelty Verified)**: `{ng_status}`"
        )

    outcome_disp = eb.get("outcome_disposition")
    if outcome_disp:
        out.append(f"- **实验结论归因 (Outcome Disposition)**: `{outcome_disp}`")

    for trg in eb.get("tier_a_triggers") or []:
        if not isinstance(trg, Mapping):
            continue
        summary = str(trg.get("summary") or "").replace("\n", " ").strip()
        summary_note = f" — {summary}" if summary else ""
        out.append(
            f"- **✓ Tier A 实证触发器 (已验证 · empirically_validated=1)**: "
            f"`{trg.get('trigger_id')}` (`{trg.get('trigger_kind')}` → `{trg.get('target_kind')}`)"
            + summary_note
        )

    for trg in eb.get("tier_b_triggers") or []:
        if not isinstance(trg, Mapping):
            continue
        confirmed = bool(trg.get("confirmed"))
        summary = str(trg.get("summary") or "").replace("\n", " ").strip()
        summary_note = f" — {summary}" if summary else ""
        state_lbl = "已人工确认 (confirmed=True)" if confirmed else "待人工确认 · 隔离 [UNVERIFIED_EXTERNAL_FEEDBACK] (confirmed=False)"
        out.append(
            f"- **⚠ Tier B 外部触发器 ({state_lbl})**: "
            f"`{trg.get('trigger_id')}` (`{trg.get('trigger_kind')}` → `{trg.get('target_kind')}`)"
            + summary_note
        )
    return out


def render_dossier_markdown(dossier: dict[str, Any], *, lang: Literal["bilingual", "zh", "en"] = "bilingual") -> str:
    """Render canonical dossier into clean publication-grade Markdown."""
    blocks_by_section: dict[str, list[dict[str, Any]]] = {}
    blocks_by_id: dict[str, dict[str, Any]] = {}
    for b in dossier.get("blocks") or []:
        blocks_by_section.setdefault(b["section_id"], []).append(b)
        blocks_by_id[b["block_id"]] = b

    title_en = dossier.get("title_en") or dossier.get("topic_title") or dossier.get("run_id")
    title_zh = dossier.get("title_zh")
    if lang == "zh" and title_zh:
        header_title = title_zh
    elif lang == "bilingual" and title_zh:
        header_title = f"{title_zh}\n\n*{title_en}*"
    else:
        header_title = title_en

    audit = dossier.get("alignment_audit") or {}
    trans = dossier.get("translation") or {}
    lines: list[str] = [f"# {header_title}", ""]

    # Metadata & Audit Strip
    stages = dossier.get("stages") or {}
    stage_badges = [f"`{k}`: `{v.get('qualification')}`" for k, v in stages.items()]
    lines.append(
        f"- **工作区 / Run ID**: `{dossier.get('run_id')}` | "
        f"**文献与核验证据**: `{dossier.get('paper_count', 0)}` 篇全文 · `{dossier.get('admitted_evidence_count', 0)}` 条证据"
    )
    if stage_badges:
        lines.append("- **独立评审资格链**: " + " → ".join(stage_badges))
    if trans.get("available"):
        status_icon = "✓ 零偏移 1:1 对齐通过" if audit.get("passed") else "⚠ 部分锚点需复核"
        lines.append(
            f"- **双语一致性审计**: **{status_icon}** · "
            f"段落 `{audit.get('translated_blocks', 0)}/{audit.get('total_blocks', 0)}` · "
            f"引文 `[k]` `{audit.get('citation_anchors_matched', 0)}/{audit.get('citation_anchors_expected', 0)}` · "
            f"定量数值 `{audit.get('numeric_anchors_matched', 0)}/{audit.get('numeric_anchors_expected', 0)}` · "
            f"译者模型 `{trans.get('model')}`"
        )
    else:
        lines.append("- **文本来源**: 100% 确定性原稿组装（零大模型改写 · 尚未生成中文对照层）")
    lines.extend(_render_epistemic_markdown(dossier.get("epistemic_breakdown")))
    lines.append("")

    def sec_heading(sec_def: dict[str, str]) -> str:
        if lang == "en":
            return f"## {sec_def['num']} {sec_def['en']}"
        if lang == "zh":
            return f"## {sec_def['num']} {sec_def['zh']}"
        return f"## {sec_def['num']} {sec_def['zh']} ({sec_def['en']})"

    for sec in dossier.get("sections") or _SECTION_DEFS:
        sid = sec["id"]
        s_blocks = blocks_by_section.get(sid) or []
        if sid == "s8_references":
            refs = dossier.get("references") or []
            if not refs:
                continue
            lines.append(sec_heading(sec))
            lines.append("")
            for ref in refs:
                lines.append(f"### [{ref['num']}] {ref['paper_title']}")
                lines.append(f"- **Evidence ID**: `{ref['evidence_id']}` | **Status**: `{ref['status']}`")
                c_blk = blocks_by_id.get(ref.get("claim_block_id") or "")
                if c_blk:
                    lines.append(f"- **核验论断 (Admitted Claim)**: {_fmt_cell_md(c_blk, lang)}")
                if ref.get("quote"):
                    lines.append("")
                    lines.append("<details><summary>展开原文逐字摘录 (Verbatim Quote)</summary>")
                    lines.append("")
                    lines.append(f"> {ref['quote']}")
                    lines.append("")
                    lines.append("</details>")
                lines.append("")
            continue

        if not s_blocks and sid != "s7_resources":
            continue
        if sid == "s7_resources" and not s_blocks and not dossier.get("resource_rows"):
            continue

        lines.append(sec_heading(sec))
        lines.append("")

        if sid == "s5_experiments":
            pilots = [b for b in s_blocks if b["kind"] == "pilot_probe"]
            tier_summaries = [b for b in s_blocks if b["kind"] == "tier_summary"]
            arms = [b for b in s_blocks if b["kind"] == "condition"]
            confounds = [b for b in s_blocks if b["kind"] == "confound"]
            others = [b for b in s_blocks if b["kind"] not in {"pilot_probe", "tier_summary", "condition", "confound"}]
            if pilots:
                lines.append("### 前置探索性预实验门控 (Upfront Exploratory Pilot Probe)" if lang != "en" else "### Upfront Exploratory Pilot Probe")
                lines.append("")
                for pb in pilots:
                    lbl = pb["label_en"] if lang == "en" else (pb["label_zh"] if lang == "zh" else f"{pb['label_zh']} ({pb['label_en']})")
                    lines.append(f"- **{lbl}**: {_fmt_block_md(pb, lang)}")
                lines.append("")
            if tier_summaries:
                lines.append("### 分层验证结构 (Tiered Execution Scope)" if lang != "en" else "### Tiered Execution Scope")
                lines.append("")
                for tb in tier_summaries:
                    lbl = tb["label_en"] if lang == "en" else (tb["label_zh"] if lang == "zh" else f"{tb['label_zh']} ({tb['label_en']})")
                    lines.append(f"- **{lbl}**: {_fmt_block_md(tb, lang)}")
                lines.append("")
            if arms:
                lines.append("### 实验对照臂与消融矩阵 (Experimental Arms)" if lang != "en" else "### Experimental Arms")
                lines.append("")
                lines.append("| # | 实验臂 (Arm) | 精确操作定义 (Operational Specification) |")
                lines.append("|---|---|---|")
                for idx, arm in enumerate(arms, 1):
                    arm_name = _esc_md_cell(arm.get("meta", {}).get("arm_name") or arm.get("label_en") or f"Arm {idx}")
                    tier_tag = arm.get("meta", {}).get("tier")
                    badge = " `[Core]`" if tier_tag == "core" else (" `[Extended]`" if tier_tag == "extended" else "")
                    lines.append(f"| {idx} | **{arm_name}**{badge} | {_fmt_cell_md(arm, lang)} |")
                lines.append("")
            if confounds:
                lines.append("### 竞争性混淆解释与判别控制 (Alternative Explanations & Controls)" if lang != "en" else "### Alternative Explanations & Controls")
                lines.append("")
                lines.append("| # | 竞争性解释与实验判别机制 (Competing Explanation & Discrimination) |")
                lines.append("|---|---|")
                for idx, cf in enumerate(confounds, 1):
                    lines.append(f"| {idx} | {_fmt_cell_md(cf, lang)} |")
                lines.append("")
            for b in others:
                lines.append(_fmt_block_md(b, lang))
                lines.append("")
            continue

        if sid == "s6_analysis":
            falsifiers = [b for b in s_blocks if b["kind"] == "falsifier"]
            params = [b for b in s_blocks if b["kind"] == "analysis_param"]
            details = [b for b in s_blocks if b["kind"] == "design_detail"]
            rules = [b for b in s_blocks if b["kind"] == "decision_rule"]
            stops = [b for b in s_blocks if b["kind"] == "stop_condition"]
            for b in falsifiers:
                lines.append("### 波普尔可证伪判据 (Popperian Falsification)" if lang != "en" else "### Popperian Falsification")
                lines.append("")
                lines.append(_fmt_block_md(b, lang))
                lines.append("")
            if params:
                lines.append("### 预注册统计分析参数表 (Statistical Analysis Specification)" if lang != "en" else "### Statistical Analysis Specification")
                lines.append("")
                lines.append("| 分析维度 (Dimension) | 精确规范 (Specification) |")
                lines.append("|---|---|")
                for p in params:
                    dim = p["label_en"] if lang == "en" else (p["label_zh"] if lang == "zh" else f"{p['label_zh']}<br><small>{p['label_en']}</small>")
                    lines.append(f"| **{dim}** | {_fmt_cell_md(p, lang)} |")
                lines.append("")
            for d in details:
                lbl = d["label_en"] if lang == "en" else (d["label_zh"] if lang == "zh" else f"{d['label_zh']} ({d['label_en']})")
                lines.append(f"### {lbl}")
                lines.append("")
                lines.append(_fmt_block_md(d, lang))
                lines.append("")
            if rules:
                lines.append("### 预注册决策规则 (Decision Rules)" if lang != "en" else "### Decision Rules")
                lines.append("")
                for idx, r in enumerate(rules, 1):
                    lines.append(f"{idx}. {_fmt_block_md(r, lang)}")
                    lines.append("")
            if stops:
                lines.append("### 硬性中止条件 (Stop Conditions)" if lang != "en" else "### Stop Conditions")
                lines.append("")
                for s_blk in stops:
                    lines.append(f"- {_fmt_block_md(s_blk, lang)}")
                lines.append("")
            continue

        if sid == "s7_resources":
            t_rows = dossier.get("tiered_budget_rows") or []
            if t_rows:
                lines.append("### 三段式算力预算账本 (Tiered Compute Budget Ledger)" if lang != "en" else "### Tiered Compute Budget Ledger")
                lines.append("")
                lines.append("| 阶段 (Phase) | 独立划分 (Split) | GPU-hours | 说明 |")
                lines.append("|---|---|---|---|")
                for tr in t_rows:
                    p_lbl = tr["phase_en"] if lang == "en" else (tr["phase_zh"] if lang == "zh" else f"{tr['phase_zh']} ({tr['phase_en']})")
                    lines.append(f"| **{p_lbl}** | `{_esc_md_cell(tr.get('split_id') or '')}` | `{tr.get('gpu_hours')}` | {_esc_md_cell(tr.get('note') or '')} |")
                lines.append("")
            res_rows = dossier.get("resource_rows") or []
            if res_rows:
                lines.append("### 算力与访问资源账本 (Resource Requirements)" if lang != "en" else "### Resource Requirements")
                lines.append("")
                lines.append("| 类别 | 资源标识 | 最低规格 | 说明与预算约束 |")
                lines.append("|---|---|---|---|")
                for rr in res_rows:
                    blk = blocks_by_id.get(rr.get("block_id") or "")
                    desc = _fmt_cell_md(blk, lang) if blk else ""
                    lines.append(
                        f"| `{rr.get('category')}` | `{rr.get('need_id')}` | `{_esc_md_cell(rr.get('spec') or '')}` | {desc} |"
                    )
                lines.append("")
            for kind_key, head_zh, head_en in (
                ("carried_limit", "独立评审保留前提 (Carried Prerequisites)", "Carried Verification Prerequisites"),
                ("limitation", "实验设计已知边界 (Limitations)", "Limitations"),
                ("risk", "潜在风险 (Risks)", "Risks"),
                ("unknown", "待核验未知项 (Open Unknowns)", "Open Unknowns"),
            ):
                subset = [b for b in s_blocks if b["kind"] == kind_key]
                if not subset:
                    continue
                lines.append(f"### {head_en if lang == 'en' else head_zh}")
                lines.append("")
                for item in subset:
                    lines.append(f"- {_fmt_block_md(item, lang)}")
                lines.append("")
            continue

        # Standard rendering for §1, §2, §3, §4
        for blk in s_blocks:
            kind = blk["kind"]
            if kind == "rq":
                rq_id = blk.get("meta", {}).get("rq_id") or blk.get("label_en")
                lines.append(f"- **`{rq_id}`**: {_fmt_block_md(blk, lang)}")
                lines.append("")
            elif kind in {"constraint", "exclusion"}:
                tag = blk["label_en"] if lang == "en" else blk["label_zh"]
                lines.append(f"- **{tag}**: {_fmt_block_md(blk, lang)}")
            elif kind == "method_step":
                idx = blk.get("meta", {}).get("step_index") or ""
                heading = _LEADING_STEP_PREFIX_RE.sub("", str(blk.get("meta", {}).get("step_heading") or blk.get("label_en") or "")).strip()
                if not heading or _GENERIC_HEADING_RE.match(heading):
                    heading = _derive_concise_heading(blk.get("en_text") or "", fallback_prefix="Step", index=int(idx) if str(idx).isdigit() else 1)
                lines.append(f"#### {idx}. {heading}")
                lines.append("")
                lines.append(_fmt_block_md(blk, lang))
                lines.append("")
            elif kind == "claim":
                lines.append(f"- **[{blk.get('label_en')}]** {_fmt_block_md(blk, lang)}")
                lines.append("")
            else:
                lbl = blk["label_en"] if lang == "en" else (blk["label_zh"] if lang == "zh" else f"{blk['label_zh']} ({blk['label_en']})")
                if lbl:
                    lines.append(f"### {lbl}")
                    lines.append("")
                lines.append(_fmt_block_md(blk, lang))
                lines.append("")

    # Collapsed Machine DAG Appendix
    appendix = dossier.get("protocol_appendix") or []
    if appendix:
        lines.append("---")
        lines.append("")
        lines.append("<details>")
        lines.append(
            f"<summary><strong>技术附录：已剥离的下游机器执行 DAG 节点摘要 ({len(appendix)} 个节点 · 完整系统提示词保留在下游 JSON 契约中)</strong></summary>"
        )
        lines.append("")
        lines.append("| Node ID | Kind | Dependencies | Purpose | Stripped Prompt Size |")
        lines.append("|---|---|---|---|---|")
        for node in appendix:
            deps = ", ".join(node.get("dependencies") or []) or "—"
            lines.append(
                f"| `{node['node_id']}` | `{node['kind']}` | `{deps}` | {_esc_md_cell(node['purpose'])} | `{node['prompt_chars_stripped']:,} chars` |"
            )
        lines.append("")
        lines.append("</details>")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def _linkify_citations_html(text: str) -> str:
    """Escape HTML and convert [1], [2, 5] markers into clickable superscript bibliography links."""
    escaped = _html.escape(text or "")

    def _repl(match: re.Match[str]) -> str:
        parts = [p.strip() for p in match.group(1).split(",") if p.strip().isdigit()]
        links = ", ".join(f'<a class="cit-ref" href="#ref-{n}">[{n}]</a>' for n in parts)
        return f"<sup>{links}</sup>"

    return _CITATION_BRACKET_RE.sub(_repl, escaped)


def _render_block_html(blk: dict[str, Any]) -> str:
    en_html = _linkify_citations_html(blk.get("en_text") or "")
    zh_txt = blk.get("zh_text") or ""
    if zh_txt:
        zh_html = _linkify_citations_html(zh_txt)
        return (
            f'<div class="bi-block">'
            f'<div class="bi-zh">{zh_html}</div>'
            f'<div class="bi-en"><span class="en-tag">EN</span>{en_html}</div>'
            f"</div>"
        )
    return f'<div class="bi-block"><div class="bi-en bi-only">{en_html}</div></div>'


def _render_epistemic_html(eb: Mapping[str, Any] | None) -> str:
    if not isinstance(eb, Mapping):
        return ""
    counts = eb.get("counts") if isinstance(eb.get("counts"), Mapping) else {}
    total = int(eb.get("total_tagged") or sum(int(v or 0) for v in counts.values()))
    tag_defs = [
        ("observed_data", "[OBSERVED_DATA]", "ep-observed"),
        ("cited_literature", "[CITED_LITERATURE]", "ep-cited"),
        ("interpretation", "[INTERPRETATION]", "ep-interp"),
        ("unverified_external_feedback", "[UNVERIFIED_EXTERNAL_FEEDBACK]", "ep-unverified"),
    ]
    if int(counts.get("method_proposal") or 0) > 0:
        tag_defs.append(("method_proposal", "[METHOD_PROPOSAL]", "ep-method"))

    segments: list[str] = []
    pills: list[str] = []
    for key, label, cls in tag_defs:
        cnt = int(counts.get(key) or 0)
        pct = (cnt * 100.0 / total) if total > 0 else 0.0
        esc_label = _html.escape(label, quote=True)
        if total > 0 and cnt > 0:
            segments.append(
                f'<span class="ep-seg {cls}" style="width:{pct:.2f}%" '
                f'title="{esc_label}: {cnt} ({pct:.1f}%)"></span>'
            )
        pills.append(
            f'<span class="ep-pill {cls}-pill" data-epistemic-tag="{_html.escape(key, quote=True)}">'
            f'<span class="ep-dot {cls}"></span>'
            f'<code>{esc_label}</code> <strong>{cnt}</strong> ({pct:.1f}%)</span>'
        )

    badges: list[str] = []
    novelty_verified = eb.get("novelty_verified")
    ng = eb.get("novelty_grounding") if isinstance(eb.get("novelty_grounding"), Mapping) else {}
    ng_status = str(ng.get("status") or ("VERIFIED_NOVEL" if novelty_verified else "UNVERIFIED"))
    esc_ng_status = _html.escape(ng_status, quote=True)
    if novelty_verified is False:
        badges.append(
            f'<span class="ep-badge badge-danger" data-testid="novelty-unverified-badge">'
            f'⚠ 新颖性未验证 (UNVERIFIED · {esc_ng_status})</span>'
        )
    elif novelty_verified is True:
        badges.append(
            f'<span class="ep-badge badge-pass" data-testid="novelty-verified-badge">'
            f'✓ 新颖性已核验 ({esc_ng_status})</span>'
        )

    outcome_disp = eb.get("outcome_disposition")
    if outcome_disp:
        disp_str = str(outcome_disp)
        esc_disp = _html.escape(disp_str, quote=True)
        if disp_str == "positive_supported":
            disp_cls = "badge-pass"
        elif disp_str in {"negative_refuted", "negative_falsified", "execution_failed"}:
            disp_cls = "badge-danger"
        else:
            disp_cls = "badge-warn"
        badges.append(
            f'<span class="ep-badge {disp_cls}" data-testid="outcome-disposition-badge">'
            f'结果归因 (outcome_disposition): <code>{esc_disp}</code></span>'
        )

    for trg in eb.get("tier_a_triggers") or []:
        if not isinstance(trg, Mapping):
            continue
        tid = _html.escape(str(trg.get("trigger_id") or ""), quote=True)
        tkind = _html.escape(str(trg.get("trigger_kind") or ""), quote=True)
        target_k = _html.escape(str(trg.get("target_kind") or ""), quote=True)
        summary = _html.escape(str(trg.get("summary") or "").strip(), quote=True)
        title_attr = f' title="{summary}"' if summary else ""
        badges.append(
            f'<span class="ep-badge badge-pass" data-testid="tier-a-trigger-badge"{title_attr}>'
            f'✓ Tier A 已实证验证 · <code>{tid}</code> ({tkind} → {target_k})'
            + (f' · {summary}' if summary else "")
            + "</span>"
        )

    for trg in eb.get("tier_b_triggers") or []:
        if not isinstance(trg, Mapping):
            continue
        confirmed = bool(trg.get("confirmed"))
        tid = _html.escape(str(trg.get("trigger_id") or ""), quote=True)
        tkind = _html.escape(str(trg.get("trigger_kind") or ""), quote=True)
        target_k = _html.escape(str(trg.get("target_kind") or ""), quote=True)
        summary = _html.escape(str(trg.get("summary") or "").strip(), quote=True)
        title_attr = f' title="{summary}"' if summary else ""
        cls = "badge-info" if confirmed else "badge-warn"
        lbl = "Tier B 已人工确认" if confirmed else "Tier B 待人工确认 (隔离 [UNVERIFIED_EXTERNAL_FEEDBACK])"
        badges.append(
            f'<span class="ep-badge {cls}" data-testid="tier-b-trigger-badge" '
            f'data-confirmed="{"true" if confirmed else "false"}"{title_attr}>'
            f'{"✓" if confirmed else "⚠"} {lbl} · <code>{tid}</code> ({tkind} → {target_k})'
            + (f' · {summary}' if summary else "")
            + "</span>"
        )

    bar_html = "".join(segments) if segments else '<span class="ep-seg ep-empty" style="width:100%"></span>'
    badges_html = f'<div class="ep-badges">{"".join(badges)}</div>' if badges else ""
    return (
        '<section class="epistemic-panel" data-testid="epistemic-breakdown-bar" aria-label="Epistemic Breakdown">'
        '<div class="epistemic-header">'
        '<strong>认识论标签分布与可信度核验 (Epistemic Breakdown)</strong>'
        f'<span class="epistemic-total">总计标记: <strong>{total}</strong></span>'
        "</div>"
        f'<div class="epistemic-bar-track" role="img" aria-label="Epistemic tag proportions">{bar_html}</div>'
        f'<div class="epistemic-pills">{"".join(pills)}</div>'
        f"{badges_html}"
        "</section>"
    )


def render_dossier_html(dossier: dict[str, Any], *, lang: Literal["bilingual", "zh", "en"] = "bilingual") -> str:
    """Render standalone publication-grade HTML with bilingual switcher and @media print PDF support."""
    blocks_by_section: dict[str, list[dict[str, Any]]] = {}
    blocks_by_id: dict[str, dict[str, Any]] = {}
    for b in dossier.get("blocks") or []:
        blocks_by_section.setdefault(b["section_id"], []).append(b)
        blocks_by_id[b["block_id"]] = b

    title_en = _html.escape(dossier.get("title_en") or dossier.get("topic_title") or dossier.get("run_id") or "")
    title_zh = _html.escape(dossier.get("title_zh") or "")
    has_zh = bool((dossier.get("translation") or {}).get("available") and title_zh)
    initial_mode = lang if (has_zh or lang == "en") else "en"

    audit = dossier.get("alignment_audit") or {}
    trans = dossier.get("translation") or {}
    if trans.get("available"):
        badge_cls = "badge-pass" if audit.get("passed") else "badge-warn"
        badge_text = (
            f"{'✓ 原稿 1:1 零偏移对齐已核验' if audit.get('passed') else '⚠ 部分锚点待核验'} · "
            f"段落 {audit.get('translated_blocks', 0)}/{audit.get('total_blocks', 0)} · "
            f"引文 [k] {audit.get('citation_anchors_matched', 0)}/{audit.get('citation_anchors_expected', 0)} · "
            f"定量数值 {audit.get('numeric_anchors_matched', 0)}/{audit.get('numeric_anchors_expected', 0)}"
        )
    else:
        badge_cls = "badge-info"
        badge_text = "✓ 100% 确定性审定原稿组装（零大模型改写）"

    stages = dossier.get("stages") or {}
    stage_pills = "".join(
        f'<span class="stage-pill">{_html.escape(k)}: <strong>{_html.escape(str(v.get("qualification") or ""))}</strong></span>'
        for k, v in stages.items()
    )

    toc_items = []
    body_sections = []
    for sec in dossier.get("sections") or _SECTION_DEFS:
        sid = sec["id"]
        s_blocks = blocks_by_section.get(sid) or []
        if sid == "s8_references" and not dossier.get("references"):
            continue
        if sid != "s8_references" and not s_blocks and not (sid == "s7_resources" and dossier.get("resource_rows")):
            continue
        toc_items.append(
            f'<a href="#{sid}"><span>{_html.escape(sec["num"])}</span> '
            f'<span class="bi-zh-inline">{_html.escape(sec["zh"])}</span>'
            f'<span class="bi-en-inline">{_html.escape(sec["en"])}</span></a>'
        )

        sec_html = [
            f'<section id="{sid}" class="dossier-section">',
            f'<h2><span class="sec-num">{_html.escape(sec["num"])}</span> '
            f'<span class="bi-zh-inline">{_html.escape(sec["zh"])}</span> '
            f'<span class="sec-en-sub">{_html.escape(sec["en"])}</span></h2>',
        ]

        if sid == "s5_experiments":
            pilots = [b for b in s_blocks if b["kind"] == "pilot_probe"]
            tier_summaries = [b for b in s_blocks if b["kind"] == "tier_summary"]
            arms = [b for b in s_blocks if b["kind"] == "condition"]
            confounds = [b for b in s_blocks if b["kind"] == "confound"]
            others = [b for b in s_blocks if b["kind"] not in {"pilot_probe", "tier_summary", "condition", "confound"}]
            if pilots:
                sec_html.append('<div class="callout-pilot"><h3>前置探索性预实验门控 <small>Upfront Exploratory Pilot Probe</small></h3>')
                for pb in pilots:
                    sec_html.append(f'<div class="pilot-item"><strong>{_html.escape(pb["label_zh"])}</strong> {_render_block_html(pb)}</div>')
                sec_html.append('</div>')
            if tier_summaries:
                sec_html.append('<h3>分层验证结构 <small>Tiered Execution Scope</small></h3><ul class="dossier-ul">')
                for tb in tier_summaries:
                    sec_html.append(f'<li><strong>{_html.escape(tb["label_zh"])}</strong>: {_render_block_html(tb)}</li>')
                sec_html.append('</ul>')
            if arms:
                sec_html.append('<h3>实验对照臂与消融矩阵 <small>Experimental Arms</small></h3>')
                sec_html.append('<table class="dossier-table"><thead><tr><th style="width:42px">#</th><th style="width:220px">实验臂 / Arm</th><th>操作定义 / Specification</th></tr></thead><tbody>')
                for idx, arm in enumerate(arms, 1):
                    arm_name = _html.escape(arm.get("meta", {}).get("arm_name") or arm.get("label_en") or f"Arm {idx}")
                    tier_tag = arm.get("meta", {}).get("tier")
                    badge = ' <span class="tier-badge core">Core</span>' if tier_tag == "core" else (' <span class="tier-badge ext">Extended</span>' if tier_tag == "extended" else "")
                    sec_html.append(f"<tr><td>{idx}</td><td><strong>{arm_name}</strong>{badge}</td><td>{_render_block_html(arm)}</td></tr>")
                sec_html.append("</tbody></table>")
            if confounds:
                sec_html.append('<h3>竞争性混淆解释与判别控制 <small>Alternative Explanations &amp; Controls</small></h3>')
                sec_html.append('<table class="dossier-table"><thead><tr><th style="width:42px">#</th><th>竞争性解释与判别控制 / Competing Explanation &amp; Discrimination</th></tr></thead><tbody>')
                for idx, cf in enumerate(confounds, 1):
                    sec_html.append(f"<tr><td>{idx}</td><td>{_render_block_html(cf)}</td></tr>")
                sec_html.append("</tbody></table>")
            for b in others:
                sec_html.append(_render_block_html(b))
        elif sid == "s6_analysis":
            for b in [x for x in s_blocks if x["kind"] == "falsifier"]:
                sec_html.append('<div class="callout-falsifier"><h3>波普尔可证伪判据 <small>Popperian Falsification</small></h3>' + _render_block_html(b) + "</div>")
            params = [x for x in s_blocks if x["kind"] == "analysis_param"]
            if params:
                sec_html.append('<h3>预注册统计分析参数 <small>Statistical Analysis Plan</small></h3>')
                sec_html.append('<table class="dossier-table"><thead><tr><th style="width:210px">分析维度 / Dimension</th><th>精确规范 / Specification</th></tr></thead><tbody>')
                for p in params:
                    sec_html.append(
                        f'<tr><td><strong>{_html.escape(p["label_zh"])}</strong><div class="dim-en">{_html.escape(p["label_en"])}</div></td>'
                        f"<td>{_render_block_html(p)}</td></tr>"
                    )
                sec_html.append("</tbody></table>")
            for d in [x for x in s_blocks if x["kind"] == "design_detail"]:
                sec_html.append(f'<h3>{_html.escape(d["label_zh"])} <small>{_html.escape(d["label_en"])}</small></h3>' + _render_block_html(d))
            rules = [x for x in s_blocks if x["kind"] == "decision_rule"]
            if rules:
                sec_html.append('<h3>预注册决策规则 <small>Decision Rules</small></h3><ol class="dossier-ol">')
                for r in rules:
                    sec_html.append(f"<li>{_render_block_html(r)}</li>")
                sec_html.append("</ol>")
            stops = [x for x in s_blocks if x["kind"] == "stop_condition"]
            if stops:
                sec_html.append('<h3>硬性中止条件 <small>Stop Conditions</small></h3><ul class="dossier-ul">')
                for st in stops:
                    sec_html.append(f"<li>{_render_block_html(st)}</li>")
                sec_html.append("</ul>")
        elif sid == "s7_resources":
            t_rows = dossier.get("tiered_budget_rows") or []
            if t_rows:
                sec_html.append('<h3>三段式算力预算账本 <small>Tiered Compute Budget Ledger</small></h3>')
                sec_html.append('<table class="dossier-table"><thead><tr><th>阶段 / Phase</th><th style="width:180px">独立划分 / Split</th><th style="width:110px">GPU-hours</th><th>说明</th></tr></thead><tbody>')
                for tr in t_rows:
                    sec_html.append(
                        f'<tr><td><strong>{_html.escape(str(tr.get("phase_zh") or ""))}</strong><div class="dim-en">{_html.escape(str(tr.get("phase_en") or ""))}</div></td>'
                        f'<td><code>{_html.escape(str(tr.get("split_id") or ""))}</code></td>'
                        f'<td><code>{_html.escape(str(tr.get("gpu_hours") or ""))}</code></td>'
                        f'<td>{_html.escape(str(tr.get("note") or ""))}</td></tr>'
                    )
                sec_html.append("</tbody></table>")
            res_rows = dossier.get("resource_rows") or []
            if res_rows:
                sec_html.append('<h3>算力与访问资源账本 <small>Resource Requirements</small></h3>')
                sec_html.append('<table class="dossier-table"><thead><tr><th style="width:90px">类别</th><th style="width:190px">资源标识</th><th style="width:180px">最低规格</th><th>说明与预算约束</th></tr></thead><tbody>')
                for rr in res_rows:
                    blk = blocks_by_id.get(rr.get("block_id") or "")
                    sec_html.append(
                        f"<tr><td><code>{_html.escape(str(rr.get('category') or ''))}</code></td>"
                        f"<td><code>{_html.escape(str(rr.get('need_id') or ''))}</code></td>"
                        f"<td><code>{_html.escape(str(rr.get('spec') or ''))}</code></td>"
                        f"<td>{_render_block_html(blk) if blk else ''}</td></tr>"
                    )
                sec_html.append("</tbody></table>")
            for kind_key, head_zh, head_en in (
                ("carried_limit", "独立评审保留前提", "Carried Verification Prerequisites"),
                ("limitation", "已知边界条件", "Limitations"),
                ("risk", "潜在风险", "Risks"),
                ("unknown", "待核验未知项", "Open Unknowns"),
            ):
                subset = [b for b in s_blocks if b["kind"] == kind_key]
                if subset:
                    sec_html.append(f'<h3>{head_zh} <small>{head_en}</small></h3><ul class="dossier-ul">')
                    for item in subset:
                        sec_html.append(f"<li>{_render_block_html(item)}</li>")
                    sec_html.append("</ul>")
        elif sid == "s8_references":
            sec_html.append('<div class="ref-list">')
            for ref in dossier.get("references") or []:
                c_blk = blocks_by_id.get(ref.get("claim_block_id") or "")
                quote_html = ""
                if ref.get("quote"):
                    quote_html = (
                        '<details class="quote-box"><summary>展开原文逐字摘录 (Verbatim Quote)</summary>'
                        f'<blockquote>{_html.escape(ref["quote"])}</blockquote></details>'
                    )
                sec_html.append(
                    f'<article id="ref-{ref["num"]}" class="ref-item">'
                    f'<div class="ref-head"><span class="ref-num">[{ref["num"]}]</span> '
                    f'<strong>{_html.escape(ref["paper_title"])}</strong> '
                    f'<code>{_html.escape(ref["evidence_id"][:16])}</code></div>'
                    + (f'<div class="ref-claim">{_render_block_html(c_blk)}</div>' if c_blk else "")
                    + quote_html
                    + "</article>"
                )
            sec_html.append("</div>")
        else:
            for blk in s_blocks:
                k = blk["kind"]
                if k == "rq":
                    rq_id = _html.escape(str(blk.get("meta", {}).get("rq_id") or blk.get("label_en")))
                    sec_html.append(f'<div class="rq-card"><span class="rq-tag">{rq_id}</span>{_render_block_html(blk)}</div>')
                elif k in {"constraint", "exclusion"}:
                    tag = _html.escape(blk["label_zh"])
                    sec_html.append(f'<div class="scope-row"><span class="scope-tag scope-{k}">{tag}</span>{_render_block_html(blk)}</div>')
                elif k == "method_step":
                    idx = blk.get("meta", {}).get("step_index") or ""
                    raw_hd = _LEADING_STEP_PREFIX_RE.sub("", str(blk.get("meta", {}).get("step_heading") or blk.get("label_en") or "")).strip()
                    if not raw_hd or _GENERIC_HEADING_RE.match(raw_hd):
                        raw_hd = _derive_concise_heading(blk.get("en_text") or "", fallback_prefix="Step", index=int(idx) if str(idx).isdigit() else 1)
                    hd = _html.escape(raw_hd)
                    sec_html.append(f'<div class="step-card"><h4><span class="step-num">{idx}</span> {hd}</h4>{_render_block_html(blk)}</div>')
                elif k == "claim":
                    tag = _html.escape(blk.get("label_en") or "")
                    sec_html.append(f'<div class="claim-card"><div class="claim-tag">{tag}</div>{_render_block_html(blk)}</div>')
                else:
                    if blk.get("label_zh") or blk.get("label_en"):
                        sec_html.append(f'<h3>{_html.escape(blk["label_zh"])} <small>{_html.escape(blk["label_en"])}</small></h3>')
                    sec_html.append(_render_block_html(blk))

        sec_html.append("</section>")
        body_sections.append("\n".join(sec_html))

    appendix_html = ""
    appendix = dossier.get("protocol_appendix") or []
    if appendix:
        rows_html = "".join(
            f"<tr><td><code>{_html.escape(n['node_id'])}</code></td>"
            f"<td><code>{_html.escape(n['kind'])}</code></td>"
            f"<td><code>{_html.escape(', '.join(n.get('dependencies') or []) or '—')}</code></td>"
            f"<td>{_html.escape(n['purpose'])}</td>"
            f"<td><code>{n['prompt_chars_stripped']:,} chars</code></td></tr>"
            for n in appendix
        )
        appendix_html = (
            '<details class="appendix-box">'
            f"<summary>技术附录：已剥离的下游机器执行 DAG 节点摘要（共 {len(appendix)} 个节点，完整系统提示词保留在下游 JSON 契约中）</summary>"
            '<table class="dossier-table"><thead><tr><th>Node ID</th><th>Kind</th><th>Dependencies</th><th>Purpose</th><th>Stripped Prompts</th></tr></thead>'
            f"<tbody>{rows_html}</tbody></table></details>"
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title_zh or title_en} — E-DARA Research Dossier</title>
<style>
:root{{--ink:#17253a;--muted:#58677d;--line:#dce3ee;--accent:#1d51b8;--accent-soft:#eef4ff;--bg:#f6f8fb;--card:#ffffff;--green:#1c6e4b;--green-bg:#eaf7f0;--warn:#8f5814;--warn-bg:#fff6e6}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:15.5px/1.78 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans SC","Microsoft YaHei","Segoe UI",sans-serif}}
.toolbar{{position:sticky;top:0;z-index:20;background:rgba(255,255,255,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);padding:10px 24px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
.mode-pills{{display:inline-flex;background:#edf2f9;padding:3px;border-radius:8px;gap:3px}}
.mode-pills button{{border:0;background:transparent;padding:6px 12px;border-radius:6px;font-size:13px;font-weight:600;color:var(--muted);cursor:pointer}}
.mode-pills button.active{{background:#fff;color:var(--accent);box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.print-btn{{border:1px solid var(--accent);background:var(--accent);color:#fff;padding:6px 14px;border-radius:7px;font-size:13px;font-weight:600;cursor:pointer}}
.page{{max-width:940px;margin:28px auto 64px;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:42px 48px;box-shadow:0 10px 35px rgba(18,40,78,.05)}}
.doc-eyebrow{{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--accent);font-weight:700;margin-bottom:8px}}
h1.title-zh{{font-size:27px;line-height:1.35;margin:0 0 8px}}
.title-en-sub{{font-size:16px;color:var(--muted);font-weight:500;line-height:1.45;margin:0 0 18px}}
.meta-bar{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px;font-size:12.5px;color:var(--muted)}}
.stage-pill{{background:#f0f4fa;border:1px solid var(--line);padding:2px 9px;border-radius:16px}}
.audit-badge{{display:inline-block;padding:7px 13px;border-radius:8px;font-size:12.5px;font-weight:600;margin-bottom:20px}}
.badge-pass{{background:var(--green-bg);color:var(--green);border:1px solid #bde3cf}}
.badge-warn{{background:var(--warn-bg);color:var(--warn);border:1px solid #f0d3a3}}
.badge-danger{{background:#fdecec;color:#991b1b;border:1px solid #f5bcbc}}
.badge-info{{background:var(--accent-soft);color:var(--accent);border:1px solid #c7dafc}}
.epistemic-panel{{background:#f8fafd;border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:0 0 22px}}
.epistemic-header{{display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:13.5px;color:var(--ink)}}
.epistemic-total{{font-size:12.5px;color:var(--muted)}}
.epistemic-bar-track{{display:flex;height:10px;border-radius:999px;overflow:hidden;background:#e6ecf5;margin:9px 0 11px}}
.ep-seg{{display:block;height:100%}}.ep-empty{{background:#dce3ee}}
.ep-observed{{background:#1c6e4b}}.ep-cited{{background:#1d51b8}}.ep-interp{{background:#6d3bb8}}.ep-unverified{{background:#c2571a}}.ep-method{{background:#0f766e}}
.epistemic-pills{{display:flex;flex-wrap:wrap;gap:7px}}
.ep-pill{{display:inline-flex;align-items:center;gap:5px;background:#fff;border:1px solid var(--line);border-radius:999px;padding:2px 10px;font-size:12px;color:var(--ink)}}
.ep-dot{{width:8px;height:8px;border-radius:50%;display:inline-block}}
.ep-badges{{display:flex;flex-wrap:wrap;gap:7px;margin-top:10px}}
.ep-badge{{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:7px;font-size:12px;font-weight:600}}
.toc{{background:#f8fafd;border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:16px 0 32px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 18px;font-size:13.5px}}
.toc a{{color:var(--ink);text-decoration:none}}.toc a:hover{{color:var(--accent);text-decoration:underline}}
.dossier-section{{margin:0 0 36px;padding-top:8px;border-top:1px solid var(--line)}}
.dossier-section h2{{font-size:20px;line-height:1.35;margin:12px 0 16px;color:#112340}}
.sec-num{{color:var(--accent);font-weight:800;margin-right:4px}}
.sec-en-sub{{font-size:13.5px;font-weight:500;color:var(--muted);margin-left:6px}}
.dossier-section h3{{font-size:15.5px;margin:18px 0 10px;color:#1b4494}}
.dossier-section h3 small{{font-weight:400;color:var(--muted);margin-left:6px;font-size:12.5px}}
.bi-block{{margin-bottom:12px}}
.bi-zh{{color:#162438}}
.bi-en{{margin-top:5px;padding:7px 11px;background:#f7f9fc;border-left:2.5px solid #c9d7ee;border-radius:0 6px 6px 0;font-size:13.5px;line-height:1.62;color:#3f5069}}
.bi-en.bi-only{{background:transparent;border-left:0;padding:0;font-size:15px;color:var(--ink)}}
.en-tag{{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.05em;background:#e4ecf8;color:#32589c;padding:1px 5px;border-radius:4px;margin-right:7px;vertical-align:1px}}
body.lang-zh .bi-en:not(.bi-only),body.lang-zh .sec-en-sub,body.lang-zh .bi-en-inline,body.lang-zh .title-en-sub{{display:none}}
body.lang-en .bi-zh,body.lang-en .bi-zh-inline,body.lang-en h1.title-zh{{display:none}}
body.lang-en .bi-en{{background:transparent;border-left:0;padding:0;margin-top:0;font-size:15px;color:var(--ink)}}
body.lang-en .en-tag{{display:none}}
body.lang-bilingual .bi-en-inline{{display:none}}
.cit-ref{{color:var(--accent);text-decoration:none;font-weight:600;padding:0 1px}}.cit-ref:hover{{text-decoration:underline}}
.dossier-table{{width:100%;border-collapse:collapse;margin:10px 0 20px;font-size:14px}}
.dossier-table th,.dossier-table td{{border:1px solid var(--line);padding:10px 12px;vertical-align:top;text-align:left}}
.dossier-table th{{background:#f3f7fc;font-size:12px;color:#475870;font-weight:700}}
.dossier-table tbody tr:nth-child(even){{background:#fcfdff}}
.dim-en{{font-size:11.5px;color:var(--muted);font-weight:400}}
.callout-falsifier{{background:#fffaf2;border:1px solid #f0d7a8;border-left:4px solid #c2781a;border-radius:8px;padding:14px 18px;margin:12px 0 20px}}
.callout-falsifier h3{{margin-top:0;color:#8a4f0a}}
.rq-card,.step-card,.claim-card,.ref-item{{background:#fbfcfe;border:1px solid var(--line);border-radius:9px;padding:13px 16px;margin-bottom:11px;page-break-inside:avoid}}
.rq-tag{{display:inline-block;background:var(--accent-soft);color:var(--accent);font-weight:700;font-size:12px;padding:2px 8px;border-radius:5px;margin-bottom:6px;font-family:ui-monospace,Consolas,monospace}}
.scope-row{{display:flex;gap:10px;align-items:flex-start;margin:8px 0}}
.scope-tag{{flex:0 0 auto;font-size:11.5px;font-weight:700;padding:2px 8px;border-radius:12px;margin-top:2px}}
.scope-constraint{{background:#eef4ff;color:#1d4fb4}}.scope-exclusion{{background:#fceeee;color:#993239}}
.step-card h4{{margin:0 0 8px;font-size:14.5px;color:#142848}}.step-num{{display:inline-grid;place-items:center;width:22px;height:22px;border-radius:50%;background:var(--accent);color:#fff;font-size:12px;margin-right:6px}}
.claim-tag{{font-size:12px;font-weight:700;color:var(--accent);margin-bottom:5px}}
.dossier-ol,.dossier-ul{{padding-left:22px}}.dossier-ol li,.dossier-ul li{{margin-bottom:10px}}
.ref-head{{font-size:14.5px;margin-bottom:6px}}.ref-num{{color:var(--accent);font-weight:800;margin-right:4px}}
.ref-item code{{font-size:11.5px;background:#eef2f7;padding:1px 6px;border-radius:4px;color:var(--muted);margin-left:6px}}
.quote-box{{margin-top:8px;font-size:13px}}.quote-box summary{{cursor:pointer;color:var(--accent);font-weight:600}}
.quote-box blockquote{{margin:8px 0 0;padding:10px 14px;border-left:3px solid #96b2e0;background:#f4f8fe;color:#2c3d55;white-space:pre-wrap}}
.appendix-box{{margin-top:28px;border:1px dashed #c4d1e4;border-radius:10px;padding:14px 18px;background:#fafcff}}
.appendix-box summary{{cursor:pointer;font-size:13.5px;color:#3d5270;font-weight:600}}
code{{font-family:ui-monospace,Consolas,monospace;font-size:12.5px}}
@media(max-width:760px){{.page{{margin:0;border-radius:0;border:0;padding:24px 18px}}.toc{{grid-template-columns:1fr}}}}
@media print{{
  body{{background:#fff;font-size:11pt;line-height:1.58}}
  .toolbar{{display:none!important}}
  .page{{margin:0;max-width:none;border:0;box-shadow:none;padding:0}}
  .dossier-section{{page-break-inside:auto}}
  .dossier-table tr,.rq-card,.step-card,.claim-card,.ref-item,.callout-falsifier{{page-break-inside:avoid}}
  a{{color:inherit;text-decoration:none}}
}}
</style>
</head>
<body class="lang-{initial_mode}">
<div class="toolbar">
  <div class="mode-pills" role="group" aria-label="语言切换">
    <button type="button" data-lang="bilingual" class="{'active' if initial_mode=='bilingual' else ''}" {'' if has_zh else 'disabled title="尚未生成中文对照"'}>中英对照</button>
    <button type="button" data-lang="zh" class="{'active' if initial_mode=='zh' else ''}" {'' if has_zh else 'disabled title="尚未生成中文对照"'}>纯中文版</button>
    <button type="button" data-lang="en" class="{'active' if initial_mode=='en' else ''}">英文审定原稿</button>
  </div>
  <button type="button" class="print-btn" onclick="window.print()">🖨 打印 / 另存为 PDF</button>
</div>
<main class="page">
  <div class="doc-eyebrow">E-DARA · Peer-Reviewed Research Proposal &amp; Experiment Blueprint</div>
  {'<h1 class="title-zh">' + title_zh + '</h1>' if has_zh else ''}
  <h1 class="{'title-en-sub' if has_zh else 'title-zh'}">{title_en}</h1>
  <div class="meta-bar">
    <span>Run: <code>{_html.escape(str(dossier.get('run_id') or ''))}</code></span>
    <span>文献: <strong>{int(dossier.get('paper_count') or 0)}</strong> 篇 · 证据: <strong>{int(dossier.get('admitted_evidence_count') or 0)}</strong> 条</span>
    {stage_pills}
  </div>
  <div class="audit-badge {badge_cls}">{_html.escape(badge_text)}</div>
  {_render_epistemic_html(dossier.get('epistemic_breakdown'))}
  <nav class="toc" aria-label="目录">{''.join(toc_items)}</nav>
  {''.join(body_sections)}
  {appendix_html}
</main>
<script>
document.querySelectorAll('.mode-pills button').forEach(btn=>{{
  btn.addEventListener('click',()=>{{
    if(btn.disabled)return;
    const m=btn.dataset.lang;
    document.body.classList.remove('lang-bilingual','lang-zh','lang-en');
    document.body.classList.add('lang-'+m);
    document.querySelectorAll('.mode-pills button').forEach(b=>b.classList.toggle('active',b===btn));
  }});
}});
</script>
</body>
</html>
"""
