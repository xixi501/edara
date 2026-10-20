"""Trusted container PID 1: bounded child execution, no framework dependency."""
from __future__ import annotations

import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import time


def main():
    entrypoint, timeout_text = sys.argv[1:]
    timeout = int(timeout_text)
    output = Path("/output")
    started = time.monotonic()
    timed_out = False
    with (output / "stdout.txt").open("wb") as stdout, (output / "stderr.txt").open("wb") as stderr:
        child = subprocess.Popen([sys.executable, "-B", "/code/" + entrypoint,
                                  "/input/input.json", "/output/result.json"],
                                 stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                 cwd="/code", start_new_session=True,
                                 env={"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONHASHSEED": "0",
                                      "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/tmp"})
        try:
            exit_code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            exit_code = 124
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    facts = {"exit_code": exit_code, "timed_out": timed_out,
             "elapsed_seconds": time.monotonic() - started,
             "child_cpu_seconds": usage.ru_utime + usage.ru_stime,
             "child_max_rss_kib": usage.ru_maxrss,
             "cgroup_limits": {}}
    for name in ("cpu.max", "memory.max", "pids.max"):
        path = Path("/sys/fs/cgroup") / name
        facts["cgroup_limits"][name] = path.read_text().strip() if path.is_file() else None
    raw = (json.dumps(facts, sort_keys=True, allow_nan=False) + "\n").encode()
    temporary = output / "runner.json.tmp"
    with temporary.open("wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(output / "runner.json")
    return exit_code if 0 <= exit_code <= 255 else 1


if __name__ == "__main__":
    raise SystemExit(main())
