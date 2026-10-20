"""Admit a selected Scout reference into the P1a evidence path."""
from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1a.db import Database
from ..p1a.runner import SliceRunner
from .db import ensure_schema


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _pdf_url(url: str) -> str:
    if "/pdf/" in url:
        value = url if url.endswith(".pdf") else url + ".pdf"
    elif "/abs/" in url:
        value = url.replace("/abs/", "/pdf/") + ".pdf"
    else:
        raise FrameworkError("pdf_url_missing", "Scout hit has no arXiv abs/pdf URL")
    return value.replace("http://", "https://", 1)


def download_pdf(url: str, target: Path, *, max_bytes: int = 64 * 1024 * 1024) -> Path:
    request = urllib.request.Request(_pdf_url(url), headers={"User-Agent": "E-DARA-scout/0.1"})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise FrameworkError("pdf_too_large", "PDF exceeds the configured size limit")
    if not raw.startswith(b"%PDF"):
        raise FrameworkError("pdf_invalid", "Downloaded bytes are not a PDF")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    return target


def _profile(path: Path) -> ModelProfile:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


class AdmissionRunner:
    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace)
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)

    def _hit(self, hit_id: str):
        row = self.db.fetchone("SELECT * FROM scout_hits WHERE hit_id=?", (hit_id,))
        if row is None:
            raise FrameworkError("scout_hit_missing", "Scout hit does not exist")
        return row

    def run(self, hit_id: str, *, document: str | Path | None = None, mode: str = "fake",
            model_config: str | Path | None = None, parser_config: dict | None = None,
            parser_workspace: str | Path | None = None, budget_microusd: int = 400_000,
            max_sections: int = 3) -> dict:
        hit = self._hit(hit_id)
        if hit["status"] == "rejected":
            raise FrameworkError("scout_hit_rejected", "A rejected Scout hit cannot be admitted")
        if document is None:
            target = self.workspace / "scout_pdfs" / f"{hit_id}.pdf"
            target = download_pdf(hit["url"], target)
        else:
            target = Path(document)
        if not target.exists():
            raise FrameworkError("document_missing", "Admission document does not exist")

        runner = SliceRunner(self.workspace, paper_path=target, title=hit["title"], client=None,
                             parser_config=parser_config, parser_workspace=parser_workspace,
                             max_sections=max_sections, mode=mode, budget_microusd=budget_microusd)
        try:
            if mode == "fake":
                client = FakeModelClient(runner.db, atomizer=heuristic_fake_atomizer,
                                         linker=heuristic_fake_linker)
            else:
                if model_config is None:
                    raise FrameworkError("model_config_required", "live admission requires --model-config")
                client = LiveModelClient(runner.db, _profile(Path(model_config)),
                                         budget_microusd=runner.budget_microusd)
            runner.client = client
            result = runner.run()
        finally:
            runner.close()

        admitted = self.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='admitted'",
                                    (result.get("paper_id"),)) if result.get("paper_id") else {"n": 0}
        status = "admitted" if admitted["n"] else "admission_failed"
        self.db.execute("UPDATE scout_hits SET status=?, admitted_paper_id=?, admission_status=?, pdf_path=? WHERE hit_id=?",
                        (status, result.get("paper_id"), status, str(target), hit_id))
        self.db.conn.commit()
        self.db.event("scout", "reference_admission", hit_id,
                      {"status": status, "paper_id": result.get("paper_id"), "evidence": admitted["n"]})
        return {"hit_id": hit_id, "status": status, "paper_id": result.get("paper_id"),
                "evidence": admitted["n"], "pdf": str(target), "slice": result}

    def close(self):
        self.db.close()
