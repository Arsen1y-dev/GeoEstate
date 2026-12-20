"""A one-city offline handoff for one approved, pinned Engels source package."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile

from .exports import _atomic_json, _sync_dir, export
from .intake import CITY, PACKAGE_LIMIT, approved_policy, guard_store, ingest, parse_json
from .registry import private_output_parent, read_checked

OUT_NAME = "engels-cycle"
MEMBERS = {
    "processed/engels/enriched_listings.csv",
    "raw/engels/actuality_state.jsonl",
    "raw/engels/price_history.jsonl",
}


def _digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing_regular_cycle_member")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def _cycle_lock(state: Path):
    guard_store(state, must_exist=False)
    lock = state / ".cycle.lock"
    if lock.is_symlink() or lock.exists() and not lock.is_file():
        raise ValueError("invalid_cycle_lock")
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "a") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another_engels_handoff_is_running") from None
        yield


def _check_members(stage: Path, ready: dict):
    if not isinstance(ready, dict) or ready.get("city") != CITY or ready.get("status") != "staged_private":
        raise ValueError("unexpected_stage_origin")
    members = ready.get("members", [])
    if (not isinstance(members, list) or len(members) != len(MEMBERS)
            or not all(isinstance(row, dict) and isinstance(row.get("path"), str) for row in members)
            or {row["path"] for row in members} != MEMBERS):
        raise ValueError("stage_manifest_member_set_mismatch")
    for row in members:
        path = stage / row["path"]
        if (path.resolve() != path or not path.is_file()
                or path.stat().st_size != row.get("bytes") or _digest(path) != row.get("sha256")):
            raise ValueError("existing_stage_member_mismatch")


def _existing(output: Path, expected: dict):
    record = output / "CYCLE.json"
    if record.is_symlink() or not record.is_file() or record.stat().st_size > 65_536:
        raise ValueError("incomplete_cycle_output")
    saved = parse_json(record.read_bytes())
    if not isinstance(saved, dict) or any(saved.get(key) != value for key, value in expected.items()):
        raise ValueError("cycle_output_bound_to_different_package_policy_or_index")
    stage = output / "engels-staging"
    if stage.is_symlink() or stage.resolve() != stage:
        raise ValueError("unexpected_stage_origin")
    ready = parse_json(read_checked(stage / "READY.json", 65_536, saved["ready_sha256"]))
    _check_members(stage, ready)
    return {**saved, "status": "already_staged"}


def handoff(state: Path, package: Path, package_sha: str, policy: Path, policy_sha: str,
            index: Path, index_sha: str, output: Path, now=None):
    """Commit at most one file, then seal an isolated staging snapshot as one unit."""
    parent = private_output_parent(output)
    if output.name != OUT_NAME:
        raise ValueError("wrong_private_cycle_output_name")
    authority = approved_policy(policy, policy_sha)
    proof = {"schema": 1, "city": CITY, "package_sha256": package_sha,
             "policy_sha256": policy_sha, "registry_sha256": index_sha,
             "source": authority["source"], "network": False, "deployed": False}
    with _cycle_lock(state):
        if output.exists():
            read_checked(package, PACKAGE_LIMIT, package_sha)
            return _existing(output, proof)
        intake = ingest(state, package, package_sha, policy, policy_sha, index, index_sha, now)
        if not any(intake["counts"].get(key, 0) for key in ("captured", "verified", "withdrawn", "unknown")):
            return {**proof, "status": "no_eligible_observations", "input": intake}
        with tempfile.TemporaryDirectory(prefix=".engels-cycle-", dir=parent) as tmp_name:
            # Do not publish incomplete directories or merge into existing data.
            temp_root = Path(tmp_name)
            target = temp_root / OUT_NAME
            target.mkdir(mode=0o700)
            stage = target / "engels-staging"
            projection = export(state, stage, index, index_sha, now)
            ready_sha = _digest(stage / "READY.json")
            ready = parse_json(read_checked(stage / "READY.json", 65_536, ready_sha))
            _check_members(stage, ready)
            result = {**proof, "status": "staged_private", "input": intake,
                      "stage": projection, "ready_sha256": ready_sha}
            _atomic_json(target / "CYCLE.json", result)
            if output.exists():
                raise FileExistsError("cycle_output_already_exists")
            target.rename(output)
            _sync_dir(parent)
            return result
