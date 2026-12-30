"""Shared hash-bound evidence, run-local receipts and chained failure history."""

import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path

from pathology_filehash import stable_filehash

DEFAULT_REGISTRY = Path(
    os.environ.get("OPENMHS_FAILURE_REGISTRY")
    or Path.home() / ".local" / "state" / "openmhs" / "pathology" / "failure-history.jsonl"
).expanduser()


class GateError(ValueError):
    pass


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def filehash(path):
    try:
        return stable_filehash(path)
    except ValueError as exc:
        raise GateError(str(exc)) from exc


def need(condition, message):
    if not condition:
        raise GateError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise GateError(f"Cannot read evidence {Path(path).name}: {e}") from e


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def write_new(path, obj):
    with Path(path).open("x") as f:
        json.dump(obj, f, indent=2, allow_nan=False)
        f.write("\n")


def receipt(root, ref):
    need(isinstance(ref, dict), "Evidence reference must be an object")
    p = Path(ref.get("path", ""))
    need(
        text(ref.get("path")) and not p.is_absolute() and ".." not in p.parts,
        "Evidence must be a relative file inside the run",
    )
    q = (root / p).resolve()
    need(q.is_relative_to(root.resolve()), "Evidence symlink escapes run")
    need(q.is_file() and filehash(q) == ref.get("sha256"), f"Evidence hash mismatch or missing: {p}")
    return q


def history(path):
    need(
        Path(path).is_file(),
        "Failure history is missing. Restore it or use init-history for a fresh installation.",
    )
    rows = []
    previous = None
    ids = set()
    for line in Path(path).read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError as e:
            raise GateError("Failure registry contains invalid JSON") from e
        need(isinstance(r, dict), "Invalid failure record")
        claimed = r.pop("record_sha256", None)
        need(
            r.get("previous_sha256") == previous and digest(r) == claimed, "Failure history chain is corrupt"
        )
        need(text(r.get("failure_id")) and r["failure_id"] not in ids, "Duplicate/missing failure ID")
        need(text(r.get("task_family")) and text(r.get("failure")), "Invalid failure record fields")
        r["record_sha256"] = claimed
        rows.append(r)
        ids.add(r["failure_id"])
        previous = claimed
    return rows


def initialize_history(path):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=False)


def record_failure(path, payload):
    need(isinstance(payload, dict), "Failure must be an object")
    for k in ["failure_id", "task_family", "method_id", "failure", "evidence", "next_action"]:
        need(text(payload.get(k)), f"Failure needs {k}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        rows = history(path)
        need(
            payload["failure_id"] not in {r["failure_id"] for r in rows},
            "Failure ID already exists; history is append-only",
        )
        r = {**payload, "recorded_at": now(), "previous_sha256": rows[-1]["record_sha256"] if rows else None}
        r["record_sha256"] = digest(r)
        f.write(json.dumps(r, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return r


def review_token(row):
    return digest({"failure_id": row["failure_id"]})


def redacted_history(path, task_family):
    rows = history(path)
    return {
        "task_family": task_family,
        "registry_head": rows[-1]["record_sha256"] if rows else None,
        "reviews": [
            {"failure_token": review_token(r), "review_required": True}
            for r in rows
            if r["task_family"] == task_family
        ],
        "content_withheld": True,
        "guidance": "Use the approved GT-withheld handoff for diagnosis/change/test; tokens alone do not establish a review.",
    }
