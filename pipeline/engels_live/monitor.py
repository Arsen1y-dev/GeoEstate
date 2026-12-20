"""One bounded, offline turn of the shared monitor, protected by its run lock."""
from pathlib import Path
import os
import re
from tempfile import TemporaryDirectory

from .cycle import handoff
from .exports import due, _sync_dir
from .intake import (STORE_NAME, approved_policy, parse_json, read_package,
                     status)
from .registry import private_output_parent

BATCH = re.compile(r"[0-9]{14}-([a-f0-9]{64})\.ready\Z")


def tick(root: Path, now=None) -> dict:
    """Consume one approved delivery and atomically refresh the current worklist."""
    private_output_parent(root / "pins.json")
    state = root / "engels-intake"
    state.mkdir(mode=0o700, exist_ok=True)
    inbox = root / "inbox"
    inbox.mkdir(mode=0o700, exist_ok=True)
    private_output_parent(inbox / "check")
    queue = sorted(p for p in inbox.glob("*.ready") if BATCH.fullmatch(p.name))
    result = dict(city="engels", source="approved_file", network=False,
                  pending_before=len(queue), success=0, checked=0)
    pins = root / "pins.json"
    if not pins.is_file():
        return {**result, "status": "awaiting_approved_feed"}
    if pins.is_symlink() or pins.stat().st_size > 1024:
        raise ValueError("invalid_feed_pins")
    config = parse_json(pins.read_bytes())
    policy = root / "policy.json"
    authority = approved_policy(policy, config["policy_sha256"])
    result["status"] = "waiting_for_delivery"
    if queue:
        package = queue[0]
        digest = BATCH.fullmatch(package.name)[1]
        rows = read_package(package, digest, authority)
        captures = sum(isinstance(row, dict) and row.get("status") == "captured" for row in rows)
        if captures > 6 or len(rows) - captures > 4:
            raise ValueError("oversized_monitor_delivery")
        dest = root / digest
        dest.mkdir(mode=0o700, exist_ok=True)
        proof = handoff(state, package, digest, policy, config["policy_sha256"],
                        root / "approved-index.json", config["index_sha256"],
                        dest / "engels-cycle", now)
        receipt = proof["input"]
        result["status"] = proof["status"]
        if proof["status"] != "already_staged" and receipt["status"] == "ingested":
            counts = receipt["counts"]
            result.update(counts=counts, success=counts.get("captured", 0),
                          checked=sum(counts.get(k, 0) for k in ("verified", "unknown", "withdrawn")))
        # Keep inputs for proof/replay. A crash before rename reuses the same receipt.
        package.rename(inbox / (package.name[:-6] + ".done"))
        _sync_dir(inbox)
    if (state / STORE_NAME).is_file():
        result["offers"] = status(state)["offers"]
        with TemporaryDirectory(dir=root) as tmp:
            out = Path(tmp) / "engels-due.json"
            result["due"] = due(state, out, 4, now)["candidates"]
            os.replace(out, root / out.name)
            _sync_dir(root)
    return result
