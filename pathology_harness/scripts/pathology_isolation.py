#!/usr/bin/env python3
"""Keep ground truth, references, prior predictions and prior runs outside agent-accessible paths.

The coordinator runs this helper before a prediction session. `check` reports any
matching artifact in a path. `quarantine` lists matching entries (dry-run by
default) and, with `--apply`, moves them into the single coordinator-owned
archive directory (default: ~/.microworld/prior-artifacts, overridable with
MICROWORLD_PRIOR_ARTIFACT_ARCHIVE) that must be outside the agent-accessible
workspace. Nothing is deleted. Paseo benchmark commands reject inputs, outputs and
workspaces that overlap this archive.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys

# Match suspicious path components, not substrings in arbitrary words.
PRIOR_ARTIFACT_PATTERN = re.compile(
    r"(?:^|[._\-\s])(?:"
    r"ground[._-]?truth|groundtruth|truth|annotations?|reference|references|"
    r"answer[._-]?key|answerkey|gold(?:[._-]?answers?)?|rubrics?|grader|"
    r"evaluation[._-]?summary|previous[._-]?predictions?|prior[._-]?(?:run|output|prediction|report|artifact)s?|"
    r"target[._-]?scores?|predictions?|sealed|reports?|metrics|scores?|overlays?|"
    r"checkpoints?|weights|history|memory|runs|outputs?|labels?|masks?"
    r")(?:[._\-\s]|$)",
    re.IGNORECASE,
)
IGNORED = {".DS_Store"}
ARCHIVE_ENV = "MICROWORLD_PRIOR_ARTIFACT_ARCHIVE"


def archive_path():
    """Return the single coordinator-owned prior-artifact archive path."""
    configured = os.environ.get(ARCHIVE_ENV)
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path.home() / ".microworld" / "prior-artifacts").resolve()


def archive_contains(path):
    """Return True when path is the archive or inside it."""
    candidate = Path(path).expanduser().resolve()
    archive = archive_path()
    return candidate == archive or candidate.is_relative_to(archive)


def guard_outside_archive(path, label="Path"):
    """Reject a benchmark input or output that lives in the coordinator archive."""
    candidate = Path(path).expanduser().resolve()
    if archive_contains(candidate):
        raise ValueError(f"{label} is inside the coordinator prior-artifact archive: {candidate}")
    return candidate


def guard_workspace(workspace):
    """Require the archive to be outside an agent-accessible workspace."""
    workspace = Path(workspace).expanduser().resolve()
    archive = archive_path()
    if workspace == archive or workspace.is_relative_to(archive):
        raise ValueError("The agent-accessible workspace cannot be inside the prior-artifact archive")
    if archive.is_relative_to(workspace):
        raise ValueError("Keep the prior-artifact archive outside the agent-accessible workspace")
    return {"workspace": str(workspace), "archive": str(archive), "isolated": True}


def artifact_match(relative: Path):
    """Return the matching path component or None."""
    for part in relative.parts:
        if part in IGNORED:
            continue
        if PRIOR_ARTIFACT_PATTERN.search(part):
            return part
    return None


def find_prior_artifacts(root: Path):
    """Return minimal matching paths below root without descending into matches."""
    root = Path(root)
    if root.is_file() or root.is_symlink():
        match = artifact_match(Path(root.name))
        return [{"path": root.name, "match": match}] if match else []
    if not root.exists():
        raise ValueError(f"Path does not exist: {root}")
    found = []
    for directory, dirs, files in os.walk(root, followlinks=False):
        current = Path(directory)
        keep = []
        leaves = list(files)
        for name in sorted(dirs):
            candidate = current / name
            if candidate.is_symlink():
                leaves.append(name)
                continue
            relative = candidate.relative_to(root)
            match = artifact_match(relative)
            if match:
                found.append({"path": relative.as_posix(), "match": match})
            else:
                keep.append(name)
        dirs[:] = keep
        for name in sorted(leaves):
            relative = (current / name).relative_to(root)
            match = artifact_match(relative)
            if match:
                found.append({"path": relative.as_posix(), "match": match})
    return sorted(found, key=lambda item: item["path"])


def check_paths(paths):
    hits = []
    for path in paths:
        for item in find_prior_artifacts(Path(path)):
            hits.append({"root": str(Path(path)), **item})
    if hits:
        rendered = ", ".join(f"{Path(item['root']) / item['path']}" for item in hits[:8])
        more = f" (+{len(hits) - 8} more)" if len(hits) > 8 else ""
        raise ValueError(
            "Prior artifacts are in an agent-accessible or prediction-input path: "
            f"{rendered}{more}. Quarantine them outside that path before prediction."
        )
    return {"status": "CLEAN", "checked": [str(Path(path)) for path in paths], "artifacts": []}


def quarantine(workspace, archive=None, *, apply=False):
    workspace = Path(workspace).resolve()
    archive = Path(archive).resolve() if archive is not None else archive_path()
    if not workspace.exists():
        raise ValueError(f"Workspace does not exist: {workspace}")
    if workspace.is_file():
        raise ValueError("Quarantine expects an agent-accessible directory workspace")
    if archive == workspace or archive.is_relative_to(workspace):
        raise ValueError("Archive must be outside the agent-accessible workspace")
    if workspace.is_relative_to(archive):
        raise ValueError("Archive cannot contain the agent-accessible workspace")
    items = find_prior_artifacts(workspace)
    report = {
        "workspace": str(workspace),
        "archive": str(archive),
        "applied": bool(apply),
        "status": "CLEAN" if not items else ("QUARANTINED" if apply else "DRY_RUN"),
        "artifacts": items,
    }
    if not items or not apply:
        return report
    archive.mkdir(parents=True, exist_ok=True)
    moved = []
    for item in items:
        source = workspace / item["path"]
        destination = archive / item["path"]
        if destination.exists():
            raise ValueError(f"Archive destination already exists: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        moved.append({"original": str(source), "archived": str(destination), "match": item["match"]})
    manifest = archive / "quarantine_manifest.json"
    existing = []
    if manifest.is_file():
        existing = json.loads(manifest.read_text(encoding="utf-8")).get("moved", [])
    manifest.write_text(json.dumps(
        {"workspace": str(workspace), "archive": str(archive), "moved": [*existing, *moved]},
        indent=2, sort_keys=True,
    ) + "\n", encoding="utf-8")
    report.update(moved=moved, manifest=str(manifest))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="Fail if prior artifacts exist in an agent-accessible path")
    check.add_argument("--path", type=Path, action="append", required=True)
    guard = commands.add_parser("guard", help="Fail if the archive is inside an agent-accessible workspace")
    guard.add_argument("--workspace", type=Path, required=True)
    move = commands.add_parser("quarantine", help="Move prior artifacts to a coordinator-only archive")
    move.add_argument("--workspace", type=Path, required=True)
    move.add_argument("--archive", type=Path, default=None,
                      help="Coordinator archive (default: MICROWORLD_PRIOR_ARTIFACT_ARCHIVE or ~/.microworld/prior-artifacts)")
    move.add_argument("--apply", action="store_true", help="Actually move files; default is a dry run")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            result = check_paths(args.path)
        elif args.command == "guard":
            result = guard_workspace(args.workspace)
        else:
            result = quarantine(args.workspace, args.archive, apply=args.apply)
    except ValueError as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, indent=2))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
