"""Topic intake: create a workspace and optionally stage uploaded papers."""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, has_table, now
from ..p1a.ingest import ingest_paper


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def slug(topic: str) -> str:
    value = "".join(char.lower() if char.isalnum() else "-" for char in topic)
    value = "-".join(part for part in value.split("-") if part)[:40] or "topic"
    return value + "-" + hashlib.sha256(topic.encode("utf-8")).hexdigest()[:8]


EVIDENCE_SEARCH_POLICIES = frozenset({
    "topic-first-atom/v1",
    "topic-core-first-atom/v2",
    "idea-first-evidence/v3",
})


def create(root: str | Path, topic: str, *, mode: str, files: list[Path] | None = None,
           evidence_search_policy: str | None = "idea-first-evidence/v3",
           allow_duplicate: bool = False) -> dict:
    if evidence_search_policy is not None and evidence_search_policy not in EVIDENCE_SEARCH_POLICIES:
        raise FrameworkError("evidence_search_policy_invalid", "Unknown frozen evidence search policy")
    if mode not in {"upload", "scout"}:
        raise FrameworkError("invalid_topic_mode", mode)
    topic = " ".join(str(topic).split())
    if len(topic) < 3:
        raise FrameworkError("invalid_topic", "topic must be at least 3 characters")
    base_slug = slug(topic)
    workspace = Path(root) / base_slug
    if workspace.exists():
        if not allow_duplicate:
            raise FrameworkError("topic_exists", str(workspace))
        picked = None
        for idx in range(2, 100):
            cand = Path(root) / f"{base_slug}-r{idx}"
            if not cand.exists():
                picked = cand
                break
        if picked is None:
            import secrets
            picked = Path(root) / f"{base_slug}-{secrets.token_hex(4)}"
        workspace = picked
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True)
    documents = []
    for index, source in enumerate(files or [], 1):
        source = Path(source)
        if source.suffix.lower() != ".pdf":
            raise FrameworkError("unsupported_document", source.name)
        target = inputs / f"paper-{index:02d}{source.suffix.lower()}"
        shutil.copy2(source, target)
        documents.append({"path": str(target), "title": source.stem, "sha256": _sha(target)})
    (workspace / "topic.json").write_text(json.dumps({
        "topic": topic, "mode": mode, "documents": documents,
        **({"evidence_search_policy": evidence_search_policy} if evidence_search_policy else {}),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    db = Database(workspace / "research.db")
    db.close()
    return {"workspace": str(workspace), "topic": topic, "mode": mode, "documents": documents,
            **({"evidence_search_policy": evidence_search_policy} if evidence_search_policy else {})}


def read(workspace: str | Path) -> dict:
    path = Path(workspace) / "topic.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def ingest_uploads(workspace: str | Path, *, parser_config: dict | None = None,
                   parser_workspace: str | Path | None = None, max_sections: int = 3,
                   mode: str = "live") -> dict:
    workspace = Path(workspace)
    spec = read(workspace)
    documents = spec.get("documents") or []
    if not documents:
        return {"status": "no_uploads", "added": 0, "papers": 0}
    db = Database(workspace / "research.db")
    added = 0
    try:
        for item in documents:
            path = Path(item["path"])
            if not path.exists():
                raise FrameworkError("upload_missing", str(path))
            paper = ingest_paper(db, workspace, path, title=item.get("title") or path.stem,
                                 parser_config=parser_config, parser_workspace=parser_workspace,
                                 max_sections=max_sections, mode=mode)
            ref_id = "upload-" + item["sha256"][:16]
            title = item.get("title") or path.stem
            if has_table(db.conn, "p2_corpus"):
                with db.transaction() as conn:
                    conn.execute("INSERT OR REPLACE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,"
                                 "status,created_at) VALUES(?,?,?,?,?,?,?)",
                                 (ref_id, paper.info.paper_id, title,
                                  paper.info.raw_sha256, str(path), "ingested", now()))
            else:
                db.event(
                    paper.info.paper_id,
                    "upload_ingested",
                    ref_id,
                    {
                        "reference_id": ref_id,
                        "paper_id": paper.info.paper_id,
                        "title": title,
                        "raw_sha256": paper.info.raw_sha256,
                        "source_path": str(path),
                        "status": "ingested",
                    },
                )
            added += 1
        paper_count = (
            int(db.fetchone("SELECT COUNT(*) n FROM p2_corpus")["n"])
            if has_table(db.conn, "p2_corpus")
            else int(db.fetchone("SELECT COUNT(*) n FROM papers")["n"])
        )
        return {"status": "ingested", "added": added, "papers": paper_count}
    finally:
        db.close()
