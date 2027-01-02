"""Freeze a selected method and check its execution readiness against retained evidence."""

import os
from pathlib import Path

from pathology_evidence import digest, filehash, history, need, now, number, read, receipt, text, write_new
from pathology_routes import METHOD_ROUTE, WORKFLOW_RELEASE_ENV, require_method_route
from pathology_setup import SHA256_RE
from pathology_worker_receipt import CURRENT_REVISION, IMAGE_ID


def validate_plan(plan, root, rows, *, for_execution=False, new_plan=False):
    need(isinstance(plan, dict) and plan.get("schema_version") == 1, "Method plan schema_version must be 1")
    for k in ["task_family", "query", "source_digest", "method_id", "purpose"]:
        need(text(plan.get(k)), f"Plan needs {k}")
    routed = (
        require_task_intake(plan, root, legacy=not for_execution and "harness_revision" not in plan)
        if for_execution or plan.get("task_intake") is not None
        else None
    )
    if routed and routed["region_proposal_required"]:
        from pathology_region_proposal import validate_plan as validate_region_plan

        validate_region_plan(plan, routed["region_proposal_full_review_required"])
    need(plan["purpose"] in ["baseline", "adaptation"], "Purpose must be baseline or adaptation")
    need(plan.get("method_kind") in ["retrieval", "trained_endpoint"], "Unknown method kind")
    recipe = receipt(root, plan.get("recipe"))
    need(recipe.stat().st_size > 0, "Empty recipe")
    endpoints = plan.get("endpoints")
    need(isinstance(endpoints, list) and endpoints, "Requested endpoints are required")
    ids = []
    for e in endpoints:
        need(
            isinstance(e, dict) and text(e.get("id")) and text(e.get("requested_finding")),
            "Endpoint needs ID and requested finding",
        )
        need(type(e.get("supported")) is bool, "Endpoint support must be explicit")
        if e["supported"]:
            need(text(e.get("output_label")), "Supported endpoint needs an actual model label")
        else:
            need(text(e.get("limitation")), "Unsupported endpoint needs an exact limitation")
        ids.append(e["id"])
    need(len(set(ids)) == len(ids), "Duplicate endpoint IDs")
    relevant = [r for r in rows if r["task_family"] == plan["task_family"]]
    scale = plan.get("scale", {})
    for k in ["capture_mpp", "model_mpp", "physical_context_um"]:
        v = scale.get(k)
        need(
            isinstance(v, list) and len(v) == 2 and all(number(x) and x > 0 for x in v),
            f"Scale needs finite positive pair: {k}",
        )
    need(
        all(scale["model_mpp"][i] >= scale["capture_mpp"][i] for i in (0, 1)),
        "Final tensor would imply detail finer than captured pixels",
    )
    receipt(root, scale.get("evidence"))
    assets = plan.get("inference_assets")
    if assets is not None:
        from pathology_trial import ASSET_TYPES

        need(isinstance(assets, list) and assets, "inference_assets must be a non-empty asset list")
        model = plan.get("inference_model")
        need(isinstance(model, dict), "inference_assets requires inference_model")
        paths = []
        for ref in assets:
            need(isinstance(ref, dict), "Each inference asset must be a receipt reference")
            path = receipt(root, ref)
            need(path.suffix in ASSET_TYPES, "Inference assets must be explicit weight/config/code files")
            need(path not in paths, "Inference assets cannot duplicate the same file")
            paths.append(path)
        need(
            any(
                ref.get("path") == model.get("path") and ref.get("sha256") == model.get("sha256")
                for ref in assets
            ),
            "inference_assets must include the frozen inference_model",
        )
    if for_execution or plan.get("method_route") is not None:
        require_method_route(root, plan, new_plan=new_plan, for_execution=for_execution)
    return relevant


def freeze(root, plan_path, registry):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    plan = read(plan_path)
    rows = history(registry)
    route = root / METHOD_ROUTE
    if route.is_file():
        plan["method_route"] = {"path": METHOD_ROUTE, "sha256": filehash(route)}
    if isinstance(plan, dict):
        plan["harness_revision"] = CURRENT_REVISION
    if isinstance(plan, dict):
        release = os.environ.get(WORKFLOW_RELEASE_ENV)
        need(isinstance(release, str) and SHA256_RE.fullmatch(release),
             "Freezing a new method plan requires the verified server workflow release hash")
        if "workflow_release" in plan:
            need(plan["workflow_release"] == release,
                 "Plan workflow_release differs from the verified server release")
        plan["workflow_release"] = release
    if isinstance(plan, dict) and "worker_image" in plan:
        need(
            isinstance(plan["worker_image"], str) and IMAGE_ID.fullmatch(plan["worker_image"]),
            "Freeze a content-addressed worker image ID",
        )
    if isinstance(plan, dict) and isinstance(plan.get("region_proposal"), dict):
        from pathology_region_proposal import MASK_OVERLAY

        plan["region_proposal"].setdefault("visualization", MASK_OVERLAY)
    relevant = validate_plan(plan, root, rows, for_execution=True, new_plan=True)
    frozen = {
        "schema_version": 1,
        "frozen_at": now(),
        "plan": plan,
        "plan_sha256": digest(plan),
        "failure_ids": [r["failure_id"] for r in relevant],
        "registry_head": rows[-1]["record_sha256"] if rows else None,
    }
    write_new(root / "method_plan.frozen.json", frozen)
    return frozen


def require_task_intake(plan, root, *, legacy=False):
    """All new execution needs intake; old receipts remain auditable, not launchable."""
    need(isinstance(plan.get("task_intake"), dict), "New pathology execution requires task_intake")
    from pathology_setup import task_intake

    routed = task_intake(read(receipt(Path(root), plan["task_intake"])), legacy=legacy)
    need(
        routed["query"] == plan.get("query") and routed["source_digest"] == plan.get("source_digest"),
        "Task intake query/source differs from plan",
    )
    return routed


def check(root, registry, *, for_execution=True):
    root = Path(root)
    frozen = read(root / "method_plan.frozen.json")
    plan = frozen.get("plan")
    need(digest(plan) == frozen.get("plan_sha256"), "Frozen plan changed")
    rows = history(registry)
    validate_plan(plan, root, rows, for_execution=for_execution)
    need(
        frozen.get("registry_head") is None or frozen["registry_head"] in {r["record_sha256"] for r in rows},
        "Failure history was truncated or replaced since plan freeze",
    )
    return {"status": "RUN_READY", "plan_sha256": frozen["plan_sha256"]}
