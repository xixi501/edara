"""Real process exit injection around the shared Subject call ledger boundary.

Scientific commitment validation is deliberately a minimal fixture here; the
StudyRepository integration tests cover its reviewed-spec authorization.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from edara.framework.domain.contracts import FrameworkError
from edara.framework.experiments.subject_service import SubjectService
from edara.framework.providers.subject import SubjectRequest, SubjectTransport
from edara.framework.storage.run_repository import RunRepository
from edara.framework.storage.workspace import Workspace
from offline_guard import allow_fixture_endpoint, install_network_guard


def main():
    configuration = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    install_network_guard()
    repository = RunRepository(Workspace(Path(configuration["workspace"])), configuration["run_id"])
    repository._commitment_for_task = lambda _db, _task: SimpleNamespace(
        commitment_id=repository.run_id + ":fixture-commitment")
    task = repository.task(configuration["task_id"])
    request = SubjectRequest.model_validate(configuration["request"])
    slot = {key: getattr(request, key) for key in ("item_id", "condition", "repetition", "subject", "round")}
    def fault(boundary, operation_id):
        if boundary == configuration.get("fault"):
            os._exit(74)
    transport = SubjectTransport(configuration["endpoint"])
    service = SubjectService(repository, transport, fault=fault)
    with allow_fixture_endpoint("127.0.0.1", urlsplit(transport.endpoint).port):
        try:
            print(json.dumps(asyncio.run(service.invoke(task, slot, request))), flush=True)
        except FrameworkError as error:
            print(json.dumps({"error": error.code}), flush=True)


if __name__ == "__main__":
    main()
