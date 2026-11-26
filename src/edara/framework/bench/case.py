"""AI Idea Bench public development-case adapter.

Only the public whitelist is accepted. Private answers, reference ideas or
scores are never read into a generation workspace.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..domain.contracts import FrameworkError


@dataclass(frozen=True)
class PaperSpec:
    reference_id: str
    title: str
    path: Path

PUBLIC_FIELDS = frozenset({"schema_version", "case_id", "split", "setting", "topic", "references", "source_boundary"})
REFERENCE_FIELDS = frozenset({"reference_id", "title", "authors", "doi", "arxiv_id", "version", "pdf_url"})
CASE_SCHEMA = "edara.ai-idea-bench-case/v1"
ROW_SCHEMA = "edara.benchmark-row/v1"


def load_public_case(path: str | Path) -> dict:
    case_path = Path(path)
    value = json.loads(case_path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != PUBLIC_FIELDS:
        raise FrameworkError("invalid_public_case", "Only the public development-case whitelist is allowed")
    if value.get("schema_version") != CASE_SCHEMA or value.get("split") != "development":
        raise FrameworkError("invalid_public_case", "Case must be a development case of the AI Idea Bench schema")
    if not isinstance(value.get("case_id"), str) or not value["case_id"].strip():
        raise FrameworkError("invalid_public_case", "case_id is required")
    if not isinstance(value.get("topic"), str) or not value["topic"].strip():
        raise FrameworkError("invalid_public_case", "topic is required")
    references = value.get("references")
    if not isinstance(references, list) or not (3 <= len(references) <= 5):
        raise FrameworkError("invalid_public_case", "A row needs 3-5 inspiration references")
    ids = set()
    for item in references:
        if not isinstance(item, dict) or set(item) != REFERENCE_FIELDS:
            raise FrameworkError("invalid_public_case", "Reference fields do not match the public whitelist")
        ref_id = item.get("reference_id")
        if not isinstance(ref_id, str) or not ref_id.strip() or ref_id in ids:
            raise FrameworkError("invalid_public_case", "reference_id must be unique and non-empty")
        if not isinstance(item.get("title"), str) or not item["title"].strip():
            raise FrameworkError("invalid_public_case", "Reference title is required")
        ids.add(ref_id)
    return value


def list_cases(root: str | Path) -> list[dict]:
    result = []
    for path in sorted(Path(root).glob("*.json")):
        try:
            case = load_public_case(path)
        except Exception:
            continue
        result.append({"case_id": case["case_id"], "topic": case["topic"],
                       "references": len(case["references"]), "path": str(path)})
    return result


def _reference_file(ref: dict, pdf_root: Path) -> Path:
    candidates = [ref["reference_id"] + ".pdf", ref["reference_id"] + ".md",
                  ref["reference_id"] + ".markdown", ref["reference_id"] + ".json"]
    url = str(ref.get("pdf_url") or "")
    if url:
        candidates.append(Path(url).name)
    for name in candidates:
        path = pdf_root / name
        if path.exists():
            return path
    raise FrameworkError("reference_file_missing",
                         f"Missing local paper for {ref['reference_id']} under {pdf_root}")


def materialize(case_path: str | Path, *, pdf_root: str | Path, output_dir: str | Path) -> dict:
    case = load_public_case(case_path)
    root = Path(pdf_root)
    out = Path(output_dir)
    inputs = out / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    references = []
    for ref in case["references"]:
        source = _reference_file(ref, root)
        target = inputs / (ref["reference_id"] + source.suffix)
        shutil.copy2(source, target)
        references.append({**ref, "path": str(target)})
    row = {"schema_version": ROW_SCHEMA, "case_id": case["case_id"], "topic": case["topic"],
           "split": case["split"], "setting": case["setting"], "source_boundary": case["source_boundary"],
           "references": references}
    row_path = out / "row.json"
    row_path.write_text(json.dumps(row, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"case_id": case["case_id"], "topic": case["topic"], "references": len(references),
            "row": str(row_path), "inputs": str(inputs)}


def papers_for_row(row_path: str | Path) -> list[PaperSpec]:
    row = json.loads(Path(row_path).read_text(encoding="utf-8"))
    if row.get("schema_version") != ROW_SCHEMA:
        raise FrameworkError("invalid_row", "Not a materialized benchmark row")
    papers = []
    for ref in row.get("references", []):
        path = Path(ref["path"])
        if not path.exists():
            raise FrameworkError("reference_file_missing", f"Missing materialized paper: {path}")
        papers.append(PaperSpec(reference_id=ref["reference_id"], title=ref["title"], path=path))
    if not (3 <= len(papers) <= 5):
        raise FrameworkError("invalid_row", "A row needs 3-5 papers")
    return papers


def p2_manifest_for_row(row_path: str | Path) -> dict:
    papers = papers_for_row(row_path)
    return {"documents": [{"reference_id": item.reference_id, "title": item.title,
                            "path": str(item.path)} for item in papers]}
