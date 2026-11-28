"""Explicit local-paper ingestion for the P1a slice.

Supported inputs: Markdown/text/JSON fixtures and PDFs through the existing
Docling child. No web search is performed in P1a; the paper is supplied by the
operator. Raw bytes are stored content-addressed; sections keep exact text and
stable identities.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from ..domain.contracts import FrameworkError
from .db import Database, now
from .models import PaperInfo, SectionInfo

_TRIAGE_QUERY: ContextVar[str | None] = ContextVar("edara_p1a_triage_query", default=None)


@contextmanager
def triage_query_scope(query: str | None):
    token = _TRIAGE_QUERY.set(query)
    try:
        yield
    finally:
        _TRIAGE_QUERY.reset(token)


@dataclass(frozen=True)
class IngestedPaper:
    info: PaperInfo
    sections: tuple[SectionInfo, ...]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def processing_scope(conn, *, writing=False):
    from ..policy import research_rounds
    scope = research_rounds.processing_scope(conn)
    if scope and writing:
        from ..execution.context import current_context, require_job
        context = current_context(conn) or {}
        if (scope != research_rounds.active_id(conn) or
                research_rounds.execution_round(conn, context.get("execution_id")) != scope):
            raise FrameworkError("source_processing_scope_invalid", "Fresh processing requires the actual active round execution")
        require_job(conn, context.get("parent_job_id") or context.get("execution_id"))
    return scope


def scoped_source_key(value, scope):
    return json.dumps({"source_key": value, "processing_scope": scope}, sort_keys=True) if scope else value


def paper_identity(raw_sha, mode, scope=None):
    suffix = "-" + _sha(scope.encode())[:16] if scope else ""
    return "paper-" + mode + "-" + raw_sha[:12] + suffix


def processing_workspace(workspace, scope):
    return Path(workspace) / "research-rounds" / scope / "sources" if scope else Path(workspace)


def _normalise(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _split_markdown(text: str) -> list[tuple[str, str]]:
    text = _normalise(text)
    matches = list(re.finditer(r"(?m)^(#{1,4})\s+(.+?)\s*$", text))
    if not matches:
        return _split_paragraphs(text)
    result: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if body:
            result.append((match.group(2).strip(), body))
    return result or _split_paragraphs(text)


def _split_paragraphs(text: str, *, target_chars: int = 2400, max_sections: int = 16) -> list[tuple[str, str]]:
    text = _normalise(text)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    result: list[tuple[str, str]] = []
    buffer: list[str] = []
    size = 0
    for paragraph in paragraphs:
        if buffer and size + len(paragraph) + 2 > target_chars:
            body = "\n\n".join(buffer).strip()
            first = re.split(r"(?<=[.!?])\s+", body, maxsplit=1)[0][:100].strip()
            result.append((first or f"Section {len(result) + 1}", body))
            buffer, size = [], 0
        buffer.append(paragraph)
        size += len(paragraph) + 2
        if len(result) >= max_sections:
            break
    if buffer and len(result) < max_sections:
        body = "\n\n".join(buffer).strip()
        first = re.split(r"(?<=[.!?])\s+", body, maxsplit=1)[0][:100].strip()
        result.append((first or f"Section {len(result) + 1}", body))
    return result


def _pdf_text(raw: bytes, parser_config: dict | None, parser_workspace: Path, *, workspace_lock=None) -> str:
    if not isinstance(parser_config, dict):
        raise FrameworkError("parser_required", "PDF ingestion requires an explicit parser config")
    missing = {"python", "resources", "resources_sha256"} - set(parser_config)
    if missing:
        raise FrameworkError("parser_required", "Parser config is missing: " + ", ".join(sorted(missing)))
    from .parser import DoclingParser
    parser_workspace.mkdir(parents=True, exist_ok=True)
    default_slots = max(1, min(8, int(os.environ.get("EDARA_PARSER_SLOTS", "3"))))
    max_slots = int(parser_config.get("max_slots", default_slots))
    warm_pool = bool(parser_config.get("warm_pool", True))
    parser = DoclingParser(
        python=parser_config["python"],
        resources=parser_config["resources"],
        workspace=parser_workspace,
        resources_sha256=parser_config["resources_sha256"],
        timeout=int(parser_config.get("timeout", 600)),
        queue_timeout=parser_config.get("queue_timeout", 1800),
        workspace_lock=workspace_lock,
        max_slots=max_slots,
        warm_pool=warm_pool,
    )
    parsed = parser.parse(raw)
    markdown = (parsed.structure or {}).get("markdown") if isinstance(parsed.structure, dict) else None
    text = markdown if isinstance(markdown, str) and markdown.strip() else parsed.text
    if not text.strip():
        raise FrameworkError("parse_failed", "Docling returned no text")
    return text


def triage_sections(
    sections: list[tuple[str, str]] | list[dict],
    query: str,
    *,
    max_sections: int = 3,
    embed_fn=None,
) -> list[dict]:
    """Rank sections dynamically against a topic/target query using RCS hybrid_rerank."""
    if max_sections <= 0 or not sections:
        return []
    from ..scout.rerank import hybrid_rerank

    items: list[dict] = []
    for idx, entry in enumerate(sections):
        if isinstance(entry, dict):
            item = dict(entry)
            item.setdefault("ordinal_index", idx)
        else:
            title, text = entry
            item = {
                "ordinal_index": idx,
                "section_id": f"sec:{idx + 1:03d}",
                "title": title,
                "text": text,
            }
        title_str = str(item.get("title") or "")
        text_str = str(item.get("text") or "")
        # Skip pure figure/table stubs when substantive prose sections exist.
        item["_is_caption_stub"] = bool(
            re.match(r"^(figure|table)\b", title_str.strip(), re.I) and len(text_str) < 200
        )
        items.append(item)

    substantive = [it for it in items if not it["_is_caption_stub"]]
    pool = substantive if len(substantive) >= min(max_sections, len(items)) else items
    ranked = hybrid_rerank(query, pool, embed_fn=embed_fn)
    cleaned: list[dict] = []
    for item in ranked[:max_sections]:
        item.pop("_is_caption_stub", None)
        cleaned.append(item)
    return cleaned


def _select(
    sections: list[tuple[str, str]],
    max_sections: int = 3,
    *,
    query: str | None = None,
    embed_fn=None,
) -> set[int]:
    """Select Top-k sections dynamically via hybrid_rerank when query is provided, or bounded spine."""
    if max_sections <= 0:
        return set()
    active_query = query if query is not None else _TRIAGE_QUERY.get()
    if isinstance(active_query, str) and active_query.strip():
        selected = triage_sections(sections, active_query, max_sections=max_sections, embed_fn=embed_fn)
        return {int(item["ordinal_index"]) for item in selected}

    body_weights = {
        "method": 2, "approach": 2, "experiment": 2, "evaluation": 2, "result": 2,
        "ablation": 2, "we propose": 2, "we present": 2, "our method": 2,
        "we optimize": 2, "we train": 2, "we evaluate": 2, "limitation": 1,
    }
    abstract, methods, experiments, other = [], [], [], []
    for index, (title, text) in enumerate(sections):
        headline = title.casefold()
        body = text[:6000].casefold()
        body_score = min(8, sum(weight for word, weight in body_weights.items() if word in body))
        if re.match(r"^(figure|table)\b", title.strip(), re.I):
            body_score -= 5
        if len(text) < 200:
            body_score -= 2
        if "abstract" in headline:
            abstract.append((20 + body_score, -index, index))
        elif any(word in headline for word in ("experiment", "result", "evaluation", "ablation",
                                                "qualitative", "localization", "existence")):
            experiments.append((14 + body_score, -index, index))
        elif any(word in headline for word in ("method", "approach", "framework", "architecture",
                                                "model", "supervision", "radiance field", "language field")):
            methods.append((15 + body_score, -index, index))
        else:
            other.append((body_score, -index, index))
    chosen: list[int] = []

    def take(pool):
        for _score, _order, index in sorted(pool, reverse=True):
            if index not in chosen:
                chosen.append(index)
                return True
        return False

    for pool in (abstract, methods, experiments):
        if len(chosen) >= max_sections:
            break
        take(pool)
    for pool in (experiments, methods, other):
        while len(chosen) < max_sections and take(pool):
            pass
    return set(sorted(chosen[:max_sections]))


def _read_sections(path: Path, text: str) -> list[tuple[str, str]]:
    suffix = path.suffix.casefold()
    if suffix == ".json":
        value = json.loads(text)
        if isinstance(value, dict) and isinstance(value.get("sections"), list):
            sections = []
            for index, item in enumerate(value["sections"], 1):
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    raise FrameworkError("invalid_paper", "JSON sections require title/text")
                sections.append((str(item.get("title") or f"Section {index}"), _normalise(item["text"])))
            return [item for item in sections if item[1]]
        if isinstance(value, dict) and isinstance(value.get("text"), str):
            return _split_markdown(value["text"])
        raise FrameworkError("invalid_paper", "JSON paper requires sections[] or text")
    if suffix in {".md", ".markdown", ".pdf"}:
        return _split_markdown(text)
    return _split_paragraphs(text)


def ingest_paper(db: Database, workspace: Path, path: Path, *, title: str | None = None,
                 parser_config: dict | None = None, parser_workspace: Path | None = None,
                 max_sections: int = 3, mode: str = "fake", query: str | None = None,
                 embed_fn=None) -> IngestedPaper:
    path = Path(path)
    if not path.is_file():
        raise FrameworkError("paper_missing", "Paper path is not a file")
    raw = path.read_bytes()
    raw_sha = _sha(raw)
    scope = processing_scope(db.conn, writing=True)
    paper_id = paper_identity(raw_sha, mode, scope)
    existing = (db.fetchone("SELECT * FROM papers WHERE paper_id=?", (paper_id,)) if scope else
                db.fetchone("SELECT * FROM papers WHERE raw_sha256=? AND mode=?", (raw_sha, mode)))
    if existing:
        info = PaperInfo(paper_id=existing["paper_id"], title=existing["title"],
                         raw_sha256=existing["raw_sha256"], source_path=existing["source_path"])
        rows = db.fetchall("SELECT * FROM sections WHERE paper_id=? ORDER BY ordinal", (info.paper_id,))
        sections = tuple(SectionInfo(section_id=r["section_id"], paper_id=r["paper_id"], ordinal=r["ordinal"],
            title=r["title"], text=r["text"], text_sha256=r["text_sha256"]) for r in rows)
        return IngestedPaper(info=info, sections=sections)

    suffix = path.suffix.casefold()
    if suffix == ".pdf":
        parse_root = processing_workspace(workspace, scope) if scope else Path(parser_workspace or workspace)
        text = (_pdf_text(raw, parser_config, parse_root, workspace_lock=workspace) if scope else
                _pdf_text(raw, parser_config, parse_root))
    else:
        text = raw.decode("utf-8-sig")
    if not text.strip():
        raise FrameworkError("paper_empty", "Paper has no text")
    sections_raw = _read_sections(path, text)
    if not sections_raw:
        raise FrameworkError("paper_empty", "Paper has no nonempty sections")
    selected = _select(sections_raw, max_sections, query=query, embed_fn=embed_fn)

    blobs = Path(workspace) / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    raw_path = blobs / (raw_sha + (path.suffix or ".bin"))
    if raw_path.exists() and scope and _sha(raw_path.read_bytes()) != raw_sha:
        raise FrameworkError("source_blob_conflict", "An existing raw blob differs from its immutable content identity")
    if not raw_path.exists():
        tmp_path = blobs / f".{raw_sha}.{os.getpid()}.{id(raw)}.tmp"
        tmp_path.write_bytes(raw)
        try:
            os.link(tmp_path, raw_path)
        except FileExistsError:
            pass
        finally:
            tmp_path.unlink(missing_ok=True)

    info = PaperInfo(paper_id=paper_id, title=title or path.stem, raw_sha256=raw_sha,
                     source_path=str(path))
    created = now()
    from ..execution.context import current_context
    context = current_context(db.conn) or {}
    receipt = {"raw_sha256": raw_sha, "sections": len(sections_raw), "selected": len(selected),
        **({"processing_scope": scope, "execution_id": context["execution_id"],
            "job_id": context.get("parent_job_id") or context["execution_id"],
            "parser_workspace": str(processing_workspace(workspace, scope))} if scope else {})}
    sections: list[SectionInfo] = []
    with db.transaction() as conn:
        # Re-check under the SQLite write lock so concurrent admissions of distinct
        # search hits resolving to identical PDF bytes remain idempotent.
        race_existing = (
            conn.execute("SELECT * FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
            if scope
            else conn.execute("SELECT * FROM papers WHERE raw_sha256=? AND mode=?", (raw_sha, mode)).fetchone()
        )
        if race_existing is not None:
            info = PaperInfo(
                paper_id=race_existing["paper_id"],
                title=race_existing["title"],
                raw_sha256=race_existing["raw_sha256"],
                source_path=race_existing["source_path"],
            )
            sec_rows = conn.execute(
                "SELECT * FROM sections WHERE paper_id=? ORDER BY ordinal", (info.paper_id,)
            ).fetchall()
            existing_sections = tuple(
                SectionInfo(
                    section_id=r["section_id"],
                    paper_id=r["paper_id"],
                    ordinal=r["ordinal"],
                    title=r["title"],
                    text=r["text"],
                    text_sha256=r["text_sha256"],
                )
                for r in sec_rows
            )
            return IngestedPaper(info=info, sections=existing_sections)
        conn.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
                     "VALUES(?,?,?,?,?,?,?,?)",
                     (paper_id, info.title, str(path), raw_sha, raw_path.name, mode, "ingested", created))
        for ordinal, (section_title, body) in enumerate(sections_raw, 1):
            section_id = f"{paper_id}:sec:{ordinal:03d}"
            section = SectionInfo(section_id=section_id, paper_id=paper_id, ordinal=ordinal,
                title=section_title[:200], text=body, text_sha256=_sha(body.encode("utf-8")))
            sections.append(section)
            conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?)",
                         (section_id, paper_id, ordinal, section.title, section.text,
                          section.text_sha256, 1 if ordinal - 1 in selected else 0, created))
        # A parsed source and its processing ownership are one publication.
        conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                     (paper_id, "paper_ingested", paper_id, json.dumps(receipt, ensure_ascii=False, sort_keys=True), created))
    return IngestedPaper(info=info, sections=tuple(sections))
