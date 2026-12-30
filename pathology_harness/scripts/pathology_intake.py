#!/usr/bin/env python3
"""Route pathology requests and create and verify portable evidence bundles.

The verifier checks acquisition and model output provenance.
Use the improvement assessment separately for performance evidence.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from typing import Any

if __name__ == "__main__" and Path(__file__).is_symlink():
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from pathology_method_gate import verify_manifest_result, verify_method
from pathology_setup import PREFLIGHT_NAME, source_intake, task_intake, validate_preflight
from pathology_virtual import verify_virtual


from skills import SCALES, required_documents
from pathology_worker_receipt import CURRENT_REVISION

LEGACY_DOCUMENTS = {"pathology/main.md", "pathology/task.md"}
REQUIRED_ARTIFACTS = (
    "source_asset",
    "scale_matched_input",
    "prediction",
    "overlay",
    "result",
    "preflight",
)
SOURCE_KINDS = {"field", "mosaic", "virtual_slide"}


def new_manifest(run_dir: Path) -> dict[str, Any]:
    """Return the versioned manifest skeleton used by ``init``."""
    return {
        "schema_version": 2,
        "harness_revision": CURRENT_REVISION,
        "run_id": run_dir.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "routing": {
            "documents_read": [],
            "task_scale": "",
            "target_labels": [],
        },
        "quality_checks": {
            "focus_passed": False,
            "coverage_passed": False,
            "overlay_qc_passed": False,
        },
        "acquisition_qc": {
            "source_kind": "",
            "focus": {
                "autofocus_used": False,
                "independent_reviewed": False,
                "method": "",
                "reviewed_tile_count": 0,
                "rejected_tile_count": 0,
                "passed": False,
            },
            "pilot": {
                "required": False,
                "identifier": "",
                "tile_count": 0,
                "review": "",
                "passed": False,
            },
            "stitch": {
                "required": False,
                "method": "",
                "reviewed_tile_count": 0,
                "passed": False,
            },
        },
        "runtime": {"verified": False, "name": "", "version": ""},
        "inference": {
            "completed": False,
            "model": "",
            "checkpoint": "",
            "training_domain": "",
            "actual_output_labels": [],
        },
        "artifacts": {
            name: (PREFLIGHT_NAME if name == "preflight" else "")
            for name in REQUIRED_ARTIFACTS
        },
    }


def init_run(run_dir: Path) -> int:
    """Create a manifest and case handoff without overwriting either file."""
    manifest_path = run_dir / "pathology_manifest.json"
    case_path = run_dir / "CURRENT_CASE.md"
    if manifest_path.exists() or case_path.exists():
        existing = " and ".join(
            str(path.name) for path in (manifest_path, case_path) if path.exists()
        )
        print(f"Refusing to overwrite existing {existing} in {run_dir}", file=sys.stderr)
        return 2

    run_dir.mkdir(parents=True, exist_ok=True)
    template_path = Path(__file__).resolve().parent.parent / "CURRENT_CASE.template.md"
    if not template_path.is_file():
        print(f"Missing case template: {template_path}", file=sys.stderr)
        return 2

    manifest_path.write_text(
        json.dumps(new_manifest(run_dir), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    case_path.write_text(template_path.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"Initialized pathology evidence bundle: {run_dir}")
    return 0


def as_mapping(value: Any, field: str, errors: list[str]) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    errors.append(f"{field} must be an object")
    return {}


def require_true(mapping: dict[str, Any], field: str, errors: list[str]) -> None:
    if mapping.get(field) is not True:
        errors.append(f"{field} must be true")


def require_text(mapping: dict[str, Any], field: str, errors: list[str]) -> None:
    if not isinstance(mapping.get(field), str) or not mapping[field].strip():
        errors.append(f"{field} must be a nonempty string")


def require_positive_int(mapping: dict[str, Any], field: str, prefix: str, errors: list[str]) -> None:
    value = mapping.get(field)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        errors.append(f"{prefix}.{field} must be a positive integer")


def verify_acquisition_qc(manifest: dict[str, Any], errors: list[str]) -> None:
    """Reject autofocus-only and unreviewed mosaic acquisition claims."""
    qc = as_mapping(manifest.get("acquisition_qc"), "acquisition_qc", errors)
    kind = qc.get("source_kind")
    if kind == "virtual_slide":
        return  # Uploaded files have no physical acquisition-QC requirement.
    if kind not in SOURCE_KINDS:
        errors.append("acquisition_qc.source_kind must be field, mosaic, or virtual_slide")

    focus = as_mapping(qc.get("focus"), "acquisition_qc.focus", errors)
    if focus.get("independent_reviewed") is not True:
        errors.append("acquisition_qc.focus.independent_reviewed must be true; autofocus alone is insufficient")
    require_text(focus, "method", errors)
    require_positive_int(focus, "reviewed_tile_count", "acquisition_qc.focus", errors)
    if focus.get("passed") is not True:
        errors.append("acquisition_qc.focus.passed must be true")

    if kind != "mosaic":
        return

    pilot = as_mapping(qc.get("pilot"), "acquisition_qc.pilot", errors)
    if pilot.get("required") is not True:
        errors.append("acquisition_qc.pilot.required must be true for a mosaic")
    require_text(pilot, "identifier", errors)
    require_positive_int(pilot, "tile_count", "acquisition_qc.pilot", errors)
    if isinstance(pilot.get("tile_count"), int) and not isinstance(pilot.get("tile_count"), bool) and pilot["tile_count"] < 4:
        errors.append("acquisition_qc.pilot.tile_count must be at least 4 for a mosaic")
    require_text(pilot, "review", errors)
    if pilot.get("passed") is not True:
        errors.append("acquisition_qc.pilot.passed must be true for a mosaic")

    stitch = as_mapping(qc.get("stitch"), "acquisition_qc.stitch", errors)
    if stitch.get("required") is not True:
        errors.append("acquisition_qc.stitch.required must be true for a mosaic")
    require_text(stitch, "method", errors)
    require_positive_int(stitch, "reviewed_tile_count", "acquisition_qc.stitch", errors)
    if stitch.get("passed") is not True:
        errors.append("acquisition_qc.stitch.passed must be true for a mosaic")


def verify_artifact(run_dir: Path, name: str, value: Any, errors: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"artifacts.{name} must be a nonempty relative file path")
        return
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts:
        errors.append(f"artifacts.{name} must stay inside the run directory")
        return
    resolved_run_dir = run_dir.resolve()
    resolved = (resolved_run_dir / candidate).resolve()
    try:
        resolved.relative_to(resolved_run_dir)
    except ValueError:
        errors.append(f"artifacts.{name} resolves outside the run directory")
        return
    if not resolved.is_file():
        errors.append(f"artifacts.{name} is missing or not a file: {value}")
    elif resolved.stat().st_size == 0:
        errors.append(f"artifacts.{name} is empty: {value}")


def verify_preflight(run_dir: Path, artifacts: dict[str, Any], errors: list[str]) -> None:
    """Require a completed, schema-valid recovery record before reporting."""
    value = artifacts.get("preflight")
    if not isinstance(value, str) or not value.strip():
        return
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts:
        return
    path = run_dir / candidate
    if not path.is_file() or path.stat().st_size == 0:
        return
    try:
        preflight = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"preflight cannot be read: {exc}")
        return
    if not isinstance(preflight, dict) or preflight.get("completed") is not True:
        errors.append("preflight.completed must be true")
    for error in validate_preflight(preflight, require_completed=True):
        errors.append("preflight." + error)


def routing_errors(route, *, virtual=False, legacy=False):
    documents = route.get("documents_read")
    if not isinstance(documents, list) or not all(isinstance(item, str) for item in documents):
        return ["routing.documents_read must be a list of document paths"]
    if legacy and LEGACY_DOCUMENTS <= set(documents):
        return []
    if legacy:
        # Translate only archived routing evidence, never a new request.
        aliases = {"tissue": "structure", "slide": "wsi"}
        old = route.get("task_scale")
        if isinstance(old, str) and old in aliases:
            route = {**route, "task_scale": aliases[old]}
        if isinstance(route.get("task_scales"), list):
            route = dict(route)
            route["task_scales"] = [aliases.get(item, item) if isinstance(item, str) else item
                                    for item in route["task_scales"]]
    scale = route.get("task_scale")
    scales = route.get("task_scales", [scale])
    if not isinstance(scales, list) or not scales or not all(
        isinstance(item, str) and item in SCALES for item in scales
    ) or scale not in scales:
        return ["routing.task_scale must identify the requested output level"]
    required = required_documents(scales, virtual=virtual, benchmark=route.get("benchmark") is True)
    missing = sorted(required.difference(documents))
    if missing:
        return ["routing.documents_read is missing: " + ", ".join(missing)]
    return []


def verify_run(run_dir: Path) -> int:
    """Verify the required pathology routing, execution, and evidence records."""
    manifest_path = run_dir / "pathology_manifest.json"
    if not manifest_path.is_file():
        print(f"Pathology provenance FAILED: missing manifest {manifest_path}", file=sys.stderr)
        return 1
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Pathology provenance FAILED: cannot read manifest: {exc}", file=sys.stderr)
        return 1
    if not isinstance(manifest, dict):
        print("Pathology provenance FAILED: manifest root must be an object", file=sys.stderr)
        return 1

    errors: list[str] = []
    verify_manifest_result(run_dir, manifest, errors)
    verify_method(run_dir, errors, manifest)
    routing = as_mapping(manifest.get("routing"), "routing", errors)
    qc = manifest.get("acquisition_qc")
    virtual = isinstance(qc, dict) and qc.get("source_kind") == "virtual_slide"
    legacy = "harness_revision" not in manifest
    frozen_path = run_dir / "method_plan.frozen.json"
    if frozen_path.is_file():
        try:
            plan = json.loads(frozen_path.read_text())["plan"]
            if "harness_revision" in plan:
                legacy = False
                if "benchmark_session" in plan and routing.get("benchmark") is not True:
                    errors.append("Record benchmark routing for a benchmark-bound method")
        except (OSError, ValueError, TypeError, KeyError):
            errors.append("Cannot verify routing against the frozen plan")
    errors.extend(routing_errors(routing, virtual=virtual, legacy=legacy))

    checks = as_mapping(manifest.get("quality_checks"), "quality_checks", errors)
    if not virtual:
        require_true(checks, "focus_passed", errors)
        require_true(checks, "coverage_passed", errors)
    verify_acquisition_qc(manifest, errors)

    runtime = as_mapping(manifest.get("runtime"), "runtime", errors)
    require_true(runtime, "verified", errors)

    inference = as_mapping(manifest.get("inference"), "inference", errors)
    require_true(inference, "completed", errors)
    for field in ("model", "checkpoint", "training_domain"):
        require_text(inference, field, errors)
    labels = inference.get("actual_output_labels")
    if not isinstance(labels, list) or not labels or not all(
        isinstance(label, str) and label.strip() for label in labels
    ):
        errors.append("inference.actual_output_labels must be a nonempty list of labels")

    artifacts = as_mapping(manifest.get("artifacts"), "artifacts", errors)
    for name in REQUIRED_ARTIFACTS:
        verify_artifact(run_dir, name, artifacts.get(name), errors)
    verify_preflight(run_dir, artifacts, errors)
    qc = manifest.get("acquisition_qc")
    if artifacts.get("source_record") and (not isinstance(qc, dict) or qc.get("source_kind") != "virtual_slide"):
        errors.append("A virtual source_record cannot be reported under physical acquisition QC")
    if isinstance(manifest.get("acquisition_qc"), dict) and manifest["acquisition_qc"].get("source_kind") == "virtual_slide":
        verify_virtual(run_dir, manifest, errors)

    if errors:
        print("Pathology provenance FAILED:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"Pathology provenance PASSED: {run_dir}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "verify"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--run-dir", type=Path, required=True)
    intake = subparsers.add_parser("intake", help="Resolve physical/virtual source before acquisition rules")
    intake.add_argument("--source", choices=["physical", "virtual_slide"])
    intake.add_argument("--organ")
    intake.add_argument("--stain")
    intake.add_argument("--objective", help="Physical slides only; ignored for virtual slides")
    intake.add_argument("--request", type=Path, help="Task request JSON with the original query and source identity")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "intake":
        if args.request:
            try:
                request = json.loads(args.request.read_text())
                print(json.dumps(task_intake(request), indent=2))
                return 0
            except (OSError, ValueError, TypeError) as exc:
                print(json.dumps({'status':'BLOCKED','pathology_result_allowed':False,'reason':str(exc)}))
                return 1
        print(json.dumps(source_intake(args.source,args.organ,args.stain,args.objective),indent=2))
        return 0
    if args.command == "init":
        return init_run(args.run_dir)
    return verify_run(args.run_dir)


if __name__ == "__main__":
    raise SystemExit(main())
