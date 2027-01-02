#!/usr/bin/env python3
"""Route pathology requests and manage preflight readiness records.

The checks in this file validate a retained record of observations made through
the supported MCP, microscope, and server tools. They intentionally do not
pretend a local process can prove remote microscope, GPU, or checkpoint state.
Use this record to make those observations explicit and machine-checkable.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from typing import Any


PREFLIGHT_NAME = "preflight.json"
CASE_STATES = {"ACTIVE", "QUEUED", "WAITING_USER", "READY", "COMPLETE"}
GPU_STATES = {"unknown", "ready", "queued", "busy"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def task_intake(request, *, legacy=False):
    """No task name grants permission for agent-authored pathology regions.

    This routes declared intent, not natural-language truth. Managed execution
    must bind this request and a worker receipt; arbitrary chat is outside it.
    """
    if not isinstance(request, dict) or request.get('schema_version') != 1:
        raise ValueError('Task request schema_version must be 1')
    for key in ('query', 'source_digest'):
        if not isinstance(request.get(key), str) or not request[key].strip():
            raise ValueError('Task request needs '+key)
    if request.get('source_kind') not in ('physical', 'virtual_slide'):
        raise ValueError('Unknown task source_kind')
    if request.get('task_type') not in ('assessment', 'region_selection', 'diagnostic_navigation',
                                       'navigation', 'retrieval', 'acquisition_check'):
        raise ValueError('Unknown pathology task_type')
    if not legacy:
        from skills import select
        for field in ("task_scale", "task_scales"):
            if field in request:
                scales = [request[field]] if field == "task_scale" else request[field]
                if not isinstance(scales, list) or not scales:
                    raise ValueError("Declare the requested output levels")
                select("", scales)
    query = request['query']
    required_labels = request.get('required_labels')
    if required_labels is not None and (not isinstance(required_labels, list) or not required_labels
            or any(not isinstance(label, str) or not label.strip() for label in required_labels)
            or len(set(required_labels)) != len(required_labels)):
        raise ValueError('required_labels must list distinct individual requested labels or outputs')
    region_proposal = request.get('region_proposal') is True or bool(re.search(
        r'\b(?:region[-_ ]proposals?|mask[-_ ]overlays?|heat[-_ ]?maps?)\b', query, re.IGNORECASE
    ))
    full_review = region_proposal
    if legacy:
        # Read the historical scope only when auditing a previously frozen plan.
        workflow = request.get('workflow')
        full_requested = workflow in ('full_harness', 'gated_harness') or bool(re.search(
            r'(?i:\bfull[-_ ]harness\b)|(?<![\w-])FH(?![\w-])', query
        ))
        model_only = workflow in ('model_only', 'plain_harness') or bool(re.search(
            r'(?i:\b(?:model[-_ ]only|plain[-_ ]harness)\b)|(?<![\w-])MO(?![\w-])', query
        ))
        full_review = region_proposal and (full_requested or not model_only)
    next_action = ('Declare every requested label in required_labels and record an independently supported model '
                   'and proposed method. Record request_scope (task request defines scope only), gate_policy '
                   '(all_gates_required) and any prior_artifacts found. Present the complete label inventory, '
                   'method and prior-artifact disclosure, then stop at WAITING_SELECTION_APPROVAL and wait for '
                   'the user decision. After task intake, unannotated specimen pixels and overviews may be '
                   'inspected; do not inspect annotations, references, checkpoint inventories, prior runs, reports, '
                   'predictions or caches before that decision. Review every label against the checkpoint, including '
                   'target tissue, geometry and validation. Present the checkpoint or adaptation choices and record '
                   'the user decision before fitting or acquiring model inputs.')
    if region_proposal:
        next_action += ' Freeze the region-proposal plan and verify the worker score raster, mask, and mask overlay.'
    if full_review:
        next_action += ' Complete and verify visual review before handing it off as complete.'
    return {'status':'MODEL_ROUTE_REQUIRED', 'pathology_workflow_required':True,
            'task_type':request['task_type'], 'source_kind':request['source_kind'],
            'source_digest':request['source_digest'], 'query':request['query'],
            'required_labels':required_labels,
            'request_scope_only':True,
            'harness_gates_required':True,
            'preapproval_gate':{
                'status':'WAITING_USER',
                'order':['route','task_intake','method_selection_proposal','user_decision'],
                'allowed_before_approval':['source_metadata','viewer_health','model_and_dataset_documentation',
                                            'unannotated_specimen_pixels_after_intake',
                                            'unannotated_specimen_overviews_after_intake'],
                'prohibited_before_approval':['annotation_or_reference_access','checkpoint_discovery','prior_run_inspection',
                                              'prior_report_or_prediction_reading','model_input_acquisition',
                                              'execution'],
            },
            'region_proposal_required':region_proposal,
            'region_proposal_full_review_required':full_review,
            'agent_visual_region_selection_allowed':False,
            'model_results_require_verified_worker':True,
            'diagnosis_allowed':False, 'pathology_result_allowed':False,
            'next_action':next_action}


def source_intake(source=None, organ=None, stain=None, objective=None):
    if source not in {None, 'physical', 'virtual_slide'}:
        raise ValueError('source must be physical or virtual_slide')
    if source is None:
        return {'status':'NEEDS_SOURCE', 'source':None,
                'question':'Analyze the physical microscope slide or a slide in the virtual viewer?',
                'next_action':'Resolve the source from the request/conversation; ask the user if ambiguous. Do not choose from an open tab alone.'}
    virtual=source=='virtual_slide'
    fields=['organ','stain'] if virtual else ['organ','stain','objective']
    metadata={key:value for key,value in dict(organ=organ,stain=stain,objective=objective).items()
              if key in fields and isinstance(value,str) and value.strip()}
    missing=[key for key in fields if key not in metadata]
    return {'status':'NEEDS_METADATA' if missing else 'READY', 'source':source,
            'specimen_metadata':metadata, 'missing_metadata':missing,
            'metadata_only':True, 'task_intake_required':True,
            'pathology_result_allowed':False, 'agent_visual_region_selection_allowed':False,
            'workflow':'pathology_harness/virtual_scanning.md' if virtual else 'pathology_harness/harness.py#physical-microscope-acquisition',
            'prompt_service':'virtual_viewer' if virtual else 'microscope',
            'human_acquisition_qc_required':not virtual,
            'objective_prompt_required':not virtual, 'agent_virtual_navigation':virtual,
            'agent_memory_required':virtual,
            'virtual_acquisition_policy':('Route first; for structure tasks compare the selected ROI with the chosen model reference and keep, expand, or scout to a subset as justified; capture ROI for cells/nuclei and use whole-slide coverage only for explicit WSI scope. No scan for non-image or blocked tasks. Models may read verified captures only.' if virtual else None),
            'agent_physical_control':False,
            'scale_source':'source MPP metadata' if virtual else 'existing physical acquisition workflow'}


def validate_virtual_metadata(metadata):
    metadata=metadata if isinstance(metadata,dict) else {}
    return ['specimen_metadata.'+key+' must be recorded (ask only if missing; do not infer from pixels)'
            for key in ('organ','stain')
            if not isinstance(metadata.get(key),str) or not metadata[key].strip()]


def new_preflight(run_dir: Path) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "run_id": run_dir.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "case_state": "ACTIVE",
        "completed": False,
        "mcp": {
            "live_ui_url": "",
            "effective_url": "",
            "reachable": False,
            "selected_roi_available": False,
        },
        "runtime": {
            "documented_environment": "",
            "executable": "",
            "imports_passed": False,
            "version": "",
        },
        "checkpoint": {"path": "", "sha256": "", "verified": False},
        "gpu": {
            "status": "unknown",
            "device": "",
            "safe_to_run": False,
            "queue_session": "",
            "launch_condition": "",
        },
        "artifact_recovery": {
            "direct_failure": "",
            "canonical_source": "",
            "mirror_url": "",
            "revision": "",
            "sha256": "",
            "destination": "",
        },
        "recovery": {"attempts": [], "next_action": ""},
    }


def _mapping(value: Any, name: str, errors: list[str]) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    errors.append(f"{name} must be an object")
    return {}


def _text(mapping: dict[str, Any], field: str, prefix: str, errors: list[str]) -> None:
    if not isinstance(mapping.get(field), str) or not mapping[field].strip():
        errors.append(f"{prefix}.{field} must be a nonempty string")


def _truth(mapping: dict[str, Any], field: str, prefix: str, errors: list[str]) -> None:
    if mapping.get(field) is not True:
        errors.append(f"{prefix}.{field} must be true")


def validate_preflight(preflight: Any, require_completed: bool = False) -> list[str]:
    """Return all schema and recovery-state errors for a preflight record."""
    errors: list[str] = []
    if not isinstance(preflight, dict):
        return ["preflight root must be an object"]

    state = preflight.get("case_state")
    if state not in CASE_STATES:
        errors.append("case_state must be one of: " + ", ".join(sorted(CASE_STATES)))
    completed = preflight.get("completed")
    if not isinstance(completed, bool):
        errors.append("completed must be a boolean")

    mcp = _mapping(preflight.get("mcp"), "mcp", errors)
    live_url = mcp.get("live_ui_url")
    effective_url = mcp.get("effective_url")
    if live_url and effective_url and live_url.rstrip("/") != effective_url.rstrip("/"):
        errors.append("mcp.live_ui_url and mcp.effective_url must match")

    runtime = _mapping(preflight.get("runtime"), "runtime", errors)
    checkpoint = _mapping(preflight.get("checkpoint"), "checkpoint", errors)
    gpu = _mapping(preflight.get("gpu"), "gpu", errors)
    artifact_recovery = _mapping(preflight.get("artifact_recovery"), "artifact_recovery", errors)
    recovery = _mapping(preflight.get("recovery"), "recovery", errors)
    if gpu.get("status") not in GPU_STATES:
        errors.append("gpu.status must be one of: " + ", ".join(sorted(GPU_STATES)))
    if not isinstance(recovery.get("attempts"), list):
        errors.append("recovery.attempts must be a list")
    if any(artifact_recovery.get(field) for field in artifact_recovery):
        for field in ("direct_failure", "canonical_source", "mirror_url", "revision", "destination"):
            _text(artifact_recovery, field, "artifact_recovery", errors)
        digest = artifact_recovery.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            errors.append("artifact_recovery.sha256 must be a lowercase 64-character SHA-256")
    if state == "QUEUED":
        if completed is True:
            errors.append("completed must be false while case_state is QUEUED")
        if gpu.get("status") != "queued":
            errors.append("gpu.status must be queued while case_state is QUEUED")
        _text(gpu, "queue_session", "gpu", errors)
        _text(gpu, "launch_condition", "gpu", errors)
    if state == "WAITING_USER":
        if completed is True:
            errors.append("completed must be false while case_state is WAITING_USER")
        _text(recovery, "next_action", "recovery", errors)

    needs_complete = require_completed or completed is True
    source_kind = preflight.get("source_kind", "physical")
    if source_kind not in {"physical", "virtual_slide"}:
        errors.append("source_kind must be physical or virtual_slide")
    if source_kind == "virtual_slide":
        source = _mapping(preflight.get("source"), "source", errors)
        if needs_complete:
            _text(source, "prompt_id", "source", errors)
            if not isinstance(source.get("slide_sha256"), str) or not SHA256_RE.fullmatch(source["slide_sha256"]):
                errors.append("source.slide_sha256 must be a SHA-256 digest")
            profile = source.get('input_profile', 'native_roi')
            if profile not in {'native_roi', 'wsi_tile_bag'}:
                errors.append('source.input_profile must be native_roi or wsi_tile_bag')
            if profile == 'wsi_tile_bag':
                _truth(source, 'retained_wsi_verified', 'source', errors)
                _truth(source, 'tile_bag_verified', 'source', errors)
                digest_key = 'model_input_sha256'
            else:
                _truth(source, "native_roi_exported", "source", errors)
                digest_key = 'native_roi_sha256'
            if not isinstance(source.get(digest_key), str) or not SHA256_RE.fullmatch(source[digest_key]):
                errors.append('source.' + digest_key + ' must be a SHA-256 digest')
            _truth(source, "remote_input_digest_verified", "source", errors)
    if needs_complete:
        if state not in {"READY", "COMPLETE"}:
            errors.append("completed preflight requires case_state READY or COMPLETE")
        _text(mcp, "live_ui_url", "mcp", errors)
        _text(mcp, "effective_url", "mcp", errors)
        _truth(mcp, "reachable", "mcp", errors)
        _truth(mcp, "selected_roi_available", "mcp", errors)
        _text(runtime, "documented_environment", "runtime", errors)
        _text(runtime, "executable", "runtime", errors)
        _text(runtime, "version", "runtime", errors)
        _truth(runtime, "imports_passed", "runtime", errors)
        _text(checkpoint, "path", "checkpoint", errors)
        if not isinstance(checkpoint.get("sha256"), str) or not SHA256_RE.fullmatch(checkpoint["sha256"]):
            errors.append("checkpoint.sha256 must be a lowercase 64-character SHA-256")
        _truth(checkpoint, "verified", "checkpoint", errors)
        if gpu.get("status") != "ready":
            errors.append("gpu.status must be ready for a completed preflight")
        _text(gpu, "device", "gpu", errors)
        _truth(gpu, "safe_to_run", "gpu", errors)
        _text(recovery, "next_action", "recovery", errors)
    return errors


def init_preflight(run_dir: Path) -> int:
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / PREFLIGHT_NAME
    if path.exists():
        print(f"Refusing to overwrite existing {path}", file=sys.stderr)
        return 2
    path.write_text(json.dumps(new_preflight(run_dir), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Initialized pathology preflight: {path}")
    return 0


def verify_preflight(run_dir: Path) -> int:
    path = run_dir / PREFLIGHT_NAME
    if not path.is_file():
        print(f"Pathology preflight FAILED: missing {path}", file=sys.stderr)
        return 1
    try:
        preflight = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Pathology preflight FAILED: cannot read {path}: {exc}", file=sys.stderr)
        return 1
    errors = validate_preflight(preflight)
    if errors:
        print("Pathology preflight FAILED:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"Pathology preflight PASSED: {path}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "verify"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--run-dir", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "init":
        return init_preflight(args.run_dir)
    return verify_preflight(args.run_dir)


if __name__ == "__main__":
    raise SystemExit(main())
