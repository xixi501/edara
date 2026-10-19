"""Program delivery failures are not another model submission opportunity."""
from copy import deepcopy
import json
import hashlib
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.review_failures import CORRECTABLE
from edara.framework.storage.proposal_context import ProposalContext
from edara.framework.storage.science_sources import digest


@pytest.mark.parametrize("defect,code", [(None, None), ("artifact", "artifact_delivery"),
    ("binding", "artifact_delivery"), ("source", "source_delivery"), ("package", "unbound_package")])
def test_actual_request_delivery_must_be_intact(defect, code):
    record = {"artifact_id": "candidate", "data": {"claim": "Bound claim"},
        "bound_materials": [{"key": "material", "original_conditions": ["Original condition"]}]}
    record["content_hash"] = digest(record["data"])
    source = {"ref": {"span_id": "span", "text_sha256": hashlib.sha256(b"Original text").hexdigest()},
        "text": "Original text"}
    payload = {"kind": "task_package", "package": {"task_id": "review"},
        "artifacts": [deepcopy(record)], "source": deepcopy(source)}
    if defect == "artifact": payload["artifacts"] = []
    if defect == "binding": payload["artifacts"][0]["bound_materials"] = []
    if defect == "source": payload["source"]["text"] = "Changed text"
    if defect == "package": payload["package"]["task_id"] = "different-review"
    package = SimpleNamespace(artifact_ids=("candidate",), context_artifact_ids=(),
        model_dump=lambda **_: {"task_id": "review"})
    repo = SimpleNamespace(_package=lambda *_: package, _any_artifact=lambda *_: record,
        _operation=lambda *_: {"request_ref": json.dumps({"run_id": "run", "sha256": "a" * 64, "size_bytes": 1})},
        blobs=SimpleNamespace(get=lambda _: payload),
        _science_reads=lambda *_: [SimpleNamespace(**source["ref"])])
    reads = [SimpleNamespace(artifact_id="candidate", content_hash=record["content_hash"])]
    task = SimpleNamespace(task_id="review", work_kind="review_proposal")
    if code:
        with pytest.raises(FrameworkError) as caught:
            ProposalContext._prepared_artifact_coverage(repo, None, task, ["received-call"], reads)
        assert caught.value.code == code and code not in CORRECTABLE
    else:
        ProposalContext._prepared_artifact_coverage(repo, None, task, ["received-call"], reads)
