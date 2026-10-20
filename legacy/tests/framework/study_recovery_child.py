"""Crash a real study process at a persisted external-result boundary."""
from __future__ import annotations

import asyncio
import json
import os
import sys

from edara.framework.experiments.study_service import StudyJobService
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
from offline_guard import install_network_guard


def main():
    install_network_guard()
    repo = Workspace(sys.argv[1]).run(sys.argv[2])
    boundary = sys.argv[3]
    def crash(actual, task_id):
        if actual == boundary:
            os._exit(86)
    calls, jobs = AsyncCalls(repo), StudyJobService(repo, fault=crash)
    for attempt in range(6):
        output = asyncio.run(run(repo, calls, jobs, resume=attempt > 0))
        if output.get("failures"):
            raise AssertionError(output["failures"])
        running = [json.loads(row["observation"]) for row in repo.inspect("study_job")
                   if json.loads(row["observation"])["status"] == "running"]
        for observation in running:
            jobs.backend.client.wait(observation["job_id"], timeout=130)
        if output["observation"]["stopped"]:
            break
    raise AssertionError("The requested real experiment crash boundary was not reached")


if __name__ == "__main__":
    main()
