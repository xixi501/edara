"""Exit a report process only after a selected durable boundary is reached."""
from __future__ import annotations

import asyncio
import os
import sys

from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace
from offline_guard import install_network_guard


def main():
    install_network_guard()
    repo = Workspace(sys.argv[1]).run(sys.argv[2])
    boundary = sys.argv[3]
    ledger = ResourceLedger(repo)
    def fault(actual, operation):
        if boundary != "after_response_saved" or actual != boundary:
            return
        row = ledger.row(operation)
        if repo.task(row["task_id"]).work_kind != "write_report":
            return
        response = row.get("response") or {}
        if any(call["name"] == "ReportDraft" for call in response.get("data", {}).get("tool_calls", ())):
            os._exit(87)
    async def hook(actual, task_id):
        if boundary == "after_science_commit" and actual == boundary and repo.task(task_id).work_kind == "write_report":
            os._exit(87)
    output = asyncio.run(run(repo, AsyncCalls(repo, fault=fault), resume=True, hooks=hook))
    raise AssertionError({"boundary_not_reached": boundary, "failures": output.get("failures")})


if __name__ == "__main__":
    main()
