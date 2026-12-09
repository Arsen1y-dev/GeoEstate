#!/bin/bash
set -euo pipefail

geoestate_root="$(cd "$(dirname "$0")/.." && pwd)"
exec "$geoestate_root/.venv/bin/python" - "$geoestate_root" "${1:-}" <<'PY'
import fcntl
import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
action = sys.argv[2]
monitoring = root / "data/monitoring"
lock_file = monitoring / ".run.lock"
log_file = monitoring / "continuous.log"
command = [
    str(root / ".venv/bin/python"), "-u", "-m", "parser.run_monitoring",
    "--continuous", "--collect-per-city", "3", "--check-per-city", "216", "90", "18",
    "--pause-seconds", "5",
]
managed = sys.platform == "darwin"
label = "local.geoestate.monitoring"
domain = f"gui/{os.getuid()}"
target = f"{domain}/{label}"

if action not in {"start", "stop", "status"}:
    raise SystemExit("Usage: parser/monitoring_service.sh start|stop|status")

monitoring.mkdir(parents=True, exist_ok=True)
if action != "status":
    service_lock = (monitoring / ".service.lock").open("a")
    fcntl.flock(service_lock, fcntl.LOCK_EX)

def running_pid():
    with lock_file.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            value = lock.read().strip()
            return int(value) if value.isdecimal() else 0
    return None

def launchctl(*args, check=True, quiet=False):
    return subprocess.run(
        ["/bin/launchctl", *args], check=check, capture_output=quiet
    )

def agent_loaded():
    return launchctl("print", target, check=False, quiet=True).returncode == 0

pid = running_pid()
if action == "start":
    if pid is not None:
        print(f"GeoEstate is already running (PID {pid or 'starting'})")
        raise SystemExit(0)
    if managed:
        agent = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        agent.parent.mkdir(parents=True, exist_ok=True)
        config = {
            "Label": label,
            "ProgramArguments": command,
            "WorkingDirectory": str(root),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": 15,
            "ExitTimeOut": 120,
            "EnvironmentVariables": {
                "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            },
            "StandardOutPath": str(log_file),
            "StandardErrorPath": str(log_file),
        }
        temporary_agent = agent.with_suffix(f".{os.getpid()}.tmp")
        temporary_agent.write_bytes(plistlib.dumps(config))
        temporary_agent.replace(agent)
        launchctl("enable", target)
        if not agent_loaded():
            launchctl("bootstrap", domain, str(agent))
        launchctl("kickstart", target)
    else:
        with log_file.open("a") as log:
            process = subprocess.Popen(
                command, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
            )
    for _ in range(200):
        started_pid = running_pid()
        if started_pid:
            print(f"GeoEstate started (PID {started_pid})")
            break
        if not managed and process.poll() is not None:
            raise SystemExit(f"GeoEstate failed to start. See {log_file}")
        time.sleep(0.1)
    else:
        raise SystemExit(f"GeoEstate startup not confirmed. See {log_file}")
elif action == "status":
    print(f"GeoEstate running (PID {pid or 'starting'})" if pid is not None else "GeoEstate stopped")
else:
    if pid is not None:
        process_command = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True
        ).stdout
        if not pid or "-m parser.run_monitoring --continuous" not in process_command:
            raise SystemExit("The lock is held by a different or starting process")
    if managed:
        launchctl("disable", target)
    if pid is not None:
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        for _ in range(120):
            if running_pid() is None:
                break
            time.sleep(1)
        else:
            raise SystemExit(f"GeoEstate is still finishing the current card. See {log_file}")
    if managed and agent_loaded():
        launchctl("bootout", target)
    print("GeoEstate stopped; checkpoint saved" if pid is not None else "GeoEstate already stopped")
PY
