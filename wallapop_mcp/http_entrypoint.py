"""HTTP container entrypoint: direct gateway or two supervised process groups.

Only used by the Linux HTTP image. Native CLI and stdio entrypoints never
start a scanner. The disabled path execs the original gateway command.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

SHUTDOWN_SECONDS = 8


def enabled() -> bool:
    value = os.environ.get("WALLAPOP_TRACKED_MONITOR_ENABLED", "true").strip().lower()
    if value not in ("true", "false"):
        raise ValueError("WALLAPOP_TRACKED_MONITOR_ENABLED must be true or false")
    return value == "true"


def _signal_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def supervise(gateway: list[str]) -> int:
    stopping = False
    children = {}
    groups = []

    def shutdown(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    code = 1
    try:
        for name, command in (
            ("scanner", [sys.executable, "-m", "wallapop_mcp.scanner"]),
            ("gateway", gateway),
        ):
            if stopping:
                break
            child = subprocess.Popen(command, start_new_session=True)
            children[child.pid] = name
            groups.append(child.pid)
        while not stopping:
            # As PID 1 also reap orphaned session children, not just our two
            # direct children. A direct child exit always tears down the pair.
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid in children:
                name = children.pop(pid)
                print(f"HTTP supervisor: {name} exited ({os.waitstatus_to_exitcode(status)})",
                      file=sys.stderr, flush=True)
                break
            if pid == 0:
                time.sleep(0.1)
        if stopping:
            code = 0
    finally:
        for pid in groups:
            _signal_group(pid, signal.SIGTERM)
        deadline = time.monotonic() + SHUTDOWN_SECONDS
        while time.monotonic() < deadline:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                time.sleep(0.1)
            else:
                children.pop(pid, None)
        # Also terminate any surviving session descendants in either group.
        for pid in groups:
            _signal_group(pid, signal.SIGKILL)
        while True:
            try:
                os.waitpid(-1, 0)
            except ChildProcessError:
                break
    return code


def main() -> int:
    gateway = sys.argv[1:]
    if not gateway:
        raise ValueError("gateway command required")
    if not enabled():
        os.execvp(gateway[0], gateway)
    return supervise(gateway)


if __name__ == "__main__":
    raise SystemExit(main())
