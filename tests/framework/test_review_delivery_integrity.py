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
from edara.framework.domain.science import ScienceDraft
from langchain_core.messages import HumanMessage, messages_to_dict
from test_science_storage import setup_science, authorize, saved


@pytest.mark.parametrize("defect,code", [(None, None), ("artifact", "artifact_delivery"),
    ("binding", "artifact_delivery"), ("source", "source_delivery"), ("source_type", "source_delivery"), ("package", "unbound_package")])
def test_actual_request_delivery_must_be_intact(tmp_path, defect, code):
    original_repo = setup_science(tmp_path)
    task = authorize(original_repo, "acquire")
    record = {"artifact_id": "candidate", "data": {"claim": "Bound claim"},
        "bound_materials": [{"key": "material", "original_conditions": ["Original condition"]}]}
    record["content_hash"] = digest(record["data"])
    source = {"ref": {"run_id": original_repo.run_id, "document_id": "document", "span_id": "span", "text_sha256": hashlib.sha256(b"Original text").hexdigest()},
        "text": "Original text"}
    payload = {"kind": "task_package", "package": {"task_id": task.task_id},
        "artifacts": [deepcopy(record)], "mandatory_spans": [deepcopy(source)]}
    if defect == "artifact": payload["artifacts"] = []
    if defect == "binding": payload["artifacts"][0]["bound_materials"] = []
    if defect == "source": payload["mandatory_spans"][0]["text"] = "Changed text"
    if defect == "source_type": payload["mandatory_spans"] = None
    if defect == "package": payload["package"]["task_id"] = "different-review"
    package = SimpleNamespace(artifact_ids=("candidate",), context_artifact_ids=(),
        model_dump=lambda **_: {"task_id": task.task_id})
    call = saved(original_repo, task, "worker/0", ScienceDraft(kind="acquire", text="Fixture draft"),
                 request={"task": task.model_dump(mode="json"), "provider_mode": "fake",
                          "messages": messages_to_dict([HumanMessage(content=json.dumps(payload))])})
    repo = SimpleNamespace(run_id=original_repo.run_id, workspace=original_repo.workspace,
        _package=lambda *_: package, _any_artifact=lambda *_: record,
        _operation=original_repo._operation, blobs=original_repo.blobs,
        _science_reads=lambda *_: [SimpleNamespace(**source["ref"])])
    reads = [SimpleNamespace(artifact_id="candidate", content_hash=record["content_hash"])]
    with original_repo.workspace.connection() as db:
        if code:
            with pytest.raises(FrameworkError) as caught:
                ProposalContext._prepared_artifact_coverage(repo, db, task, [call], reads)
            assert caught.value.code == code and code not in CORRECTABLE
        else:
            ProposalContext._prepared_artifact_coverage(repo, db, task, [call], reads)
