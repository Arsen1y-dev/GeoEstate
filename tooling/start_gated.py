#!/usr/bin/env python3
"""Start only the permanent model when an idle VPS can afford it."""
import re
import subprocess
import time
from pathlib import Path

NAME = 'geoestate-qwen-local.service'
FRAGMENT = '/etc/systemd/system/' + NAME


def command(*args):
    return subprocess.check_output(args, timeout=8, text=True, stderr=subprocess.DEVNULL)


def properties():
    return dict(line.split('=', 1) for line in command('/usr/bin/systemctl', 'show', NAME, '-p', 'ActiveState', '-p', 'FragmentPath').splitlines() if '=' in line)


def pressure():
    def avg(resource, name):
        return float(re.search(r'^' + name + r' avg10=([0-9.]+)', Path('/proc/pressure/' + resource).read_text(), re.M)[1])
    mem = int(re.search(r'^MemAvailable:\s+(\d+)', Path('/proc/meminfo').read_text(), re.M)[1])
    swap = int(re.search(r'^pswpout\s+(\d+)', Path('/proc/vmstat').read_text(), re.M)[1])
    return mem, avg('cpu','some'), avg('io','some'), avg('memory','full'), swap


def busy():
    units = command('/usr/bin/systemctl', 'list-units', '--type=service', '--state=running,activating', '--no-legend','--plain','--full','--no-pager').casefold()
    if re.search(r'geoestate[^\s]*(?:radar-batch|canary|training|model-dev|backup|restore|qwen-shadow)', units):
        return True
    names = command('/usr/bin/docker', 'ps', '--format', '{{.Names}}').casefold().splitlines()
    return any(any(token in name for token in ('canary', 'stage3-check','benchmark','training','radar-batch')) for name in names)


def safe(a, b):
    # Model not loaded yet: require extra 0.5 GiB relative to shadow inference.
    return all(x[0] >= 4000*1024 and x[1]<15 and x[2]<2 and x[3]<0.1 for x in (a,b)) and a[4]==b[4]


def run(get_properties=properties, is_busy=busy, sample=pressure, pause=time.sleep, start=None):
    if start is None:
        start = lambda: command('/usr/bin/systemctl','start','--no-block', NAME)
    try:
        initial = get_properties()
        if initial.get('ActiveState') in ('active','activating','deactivating','reloading'): return 'already_active_or_transition'
        if initial.get('FragmentPath') != FRAGMENT: return 'nonpermanent_or_missing'
        if initial.get('ActiveState') not in ('inactive','failed'): return 'unexpected_state'
        if is_busy(): return 'busy'
        a=sample(); pause(3); b=sample()
        if not safe(a,b) or is_busy(): return 'resource_guard'
        if get_properties() != initial: return 'state_changed'
        start()
        return 'start_requested_not_health_verified'
    except (OSError,ValueError,TypeError,KeyError,IndexError,subprocess.SubprocessError):
        return 'guard_unavailable'


if __name__ == '__main__':
    print(run())
