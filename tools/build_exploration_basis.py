"""Export reviewed technical atoms from one immutable v2 run into a small basis file."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from edara.agent.contracts import canonical_json_bytes
from edara.agent.exploration_basis import build_exploration_basis


def _read_object(root: Path, row) -> dict[str, object]:
    payload, blob = row
    raw = payload if payload is not None else (root / "blobs" / blob).read_bytes()
    return json.loads(raw)


def export(run_dir: Path, topic: Path, output: Path, *, maximum: int) -> dict[str, object]:
    root = run_dir.resolve() / "control" / "agent" / "v2"
    connection = sqlite3.connect(f"file:{root / 'state.sqlite3'}?mode=ro", uri=True)
    try:
        metadata = json.loads(connection.execute("SELECT payload FROM metadata").fetchone()[0])
        sequence, state_sha = connection.execute(
            "SELECT sequence,digest FROM events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        rows = connection.execute(
            "SELECT digest,object_schema,payload,blob_digest FROM objects "
            "WHERE object_schema IN ('edara.technical-atom-set/v3','edara.atom-review/v1')"
        ).fetchall()
    finally:
        connection.close()
    objects = {digest: _read_object(root, (payload, blob)) for digest, _, payload, blob in rows}
    reviews = {value["atom_set_sha256"]: (digest, value)
               for digest, value in objects.items() if value.get("schema_version") == "edara.atom-review/v1"}
    materials = []
    for digest, value in objects.items():
        if value.get("schema_version") != "edara.technical-atom-set/v3" or digest not in reviews:
            continue
        review_digest, review = reviews[digest]
        verdicts = {item["atom_id"]: item["verdict"] for item in review["items"]}
        for row in value["atoms"]:
            atom = row["technical_atom"]
            paper = atom["source_paper"]
            materials.append({
                "material_id": row["atom_id"], "kind": "technical_atom",
                "artifact_sha256": digest, "review_sha256": review_digest,
                "scientific_status": verdicts.get(row["atom_id"], "unreviewed"),
                "title": paper["title"],
                "summary": atom["mechanism"], "source_quote": atom["source_quote"],
                "source_locator": "https://arxiv.org/abs/" + paper["arxiv_id"],
                "content": atom,
            })
    # Keep accepted high-priority mechanisms/protocols first and retain rejected
    # items when room remains, so the exploratory design sees real uncertainty.
    materials.sort(key=lambda item: (
        item["scientific_status"] != "accepted",
        item["content"].get("proposal_priority") != "high",
        item["content"].get("atom_role") not in {"core_mechanism", "evaluation_protocol"},
        item["material_id"],
    ))
    selected = materials[:maximum]
    if not any(item["scientific_status"] == "rejected" for item in selected):
        rejected = next((item for item in materials if item["scientific_status"] == "rejected"), None)
        if rejected is not None:
            selected[-1] = rejected
    topic_raw = topic.read_bytes()
    source_manifest = metadata["source_manifest"]
    basis = build_exploration_basis(
        source_run_id=metadata["run_id"],
        source_state_ref={"schema_version": "edara.agent-state-ref/v2", "run_id": metadata["run_id"],
                          "sequence": sequence, "sha256": state_sha},
        source_code_identity=hashlib.sha256(canonical_json_bytes(source_manifest)).hexdigest(),
        topic_sha256=hashlib.sha256(topic_raw).hexdigest(), materials=selected,
        created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(basis, ensure_ascii=False, indent=2), encoding="utf-8")
    return basis


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--topic", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--max-materials", type=int, default=16)
    args = parser.parse_args(argv)
    if not 1 <= args.max_materials <= 128:
        parser.error("--max-materials must be between 1 and 128")
    basis = export(args.run_dir, args.topic, args.output, maximum=args.max_materials)
    print(json.dumps({"basis_id": basis["basis_id"], "materials": len(basis["materials"])}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
