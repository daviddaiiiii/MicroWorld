#!/usr/bin/env python3
"""Method gate CLI and verification of worker outputs against a frozen method."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

# Public helpers remain available to the viewer and benchmark launchers.
if __name__ == "__main__" or Path(__file__).is_symlink():
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# Preserve the historical module imports used by existing studies and viewer callers.
from pathology_evidence import (
    DEFAULT_REGISTRY,
    GateError,
    canonical,
    digest,
    filehash,
    history,
    initialize_history,
    need,
    now,
    number,
    read,
    receipt,
    record_failure,
    redacted_history,
    review_token,
    text,
    write_new,
)
from pathology_checkpoints import MATCH_FIELDS, checkpoint_limitations, proposal_limitations, usable_endpoint
from pathology_routes import (
    METHOD_ROUTE,
    ROUTE_VERSION,
    read_route,
    record_method_route,
    require_adaptation_authorization,
    require_method_route,
    require_publishable_route,
    route_status,
)
from pathology_worker_receipt import verify_worker_receipt
from pathology_plan import check, freeze, require_task_intake, validate_plan
from pathology_evaluation import assess, evaluate, improvement_summary, metrics, prediction_rows


def verify_result(run, result_ref, worker_ref, registry):
    """Bind an unchanged result to its worker receipts and frozen plan."""
    run = Path(run).resolve()
    decision = check(run, registry, for_execution=False)
    frozen = read(run / "method_plan.frozen.json")
    plan = frozen["plan"]
    result = receipt(run, result_ref)
    worker_path = receipt(run, worker_ref)
    worker = read(worker_path)
    verify_worker_receipt(worker, plan)
    need(worker.get("source_digest") == plan["source_digest"], "Result worker source mismatch")
    need(
        worker.get("method_gate", {}).get("plan_sha256") == frozen["plan_sha256"],
        "Result worker plan mismatch",
    )
    adapter = receipt(run, plan.get("inference_adapter"))
    model = receipt(run, plan.get("inference_model"))
    need(worker.get("adapter_sha256") == filehash(adapter), "Result adapter mismatch")
    need(worker.get("inference_model_sha256") == filehash(model), "Result trained model mismatch")
    if plan.get("inference_assets") is not None:
        expected_assets = sorted({filehash(receipt(run, ref)) for ref in plan["inference_assets"]})
        need(worker.get("inference_asset_sha256") == expected_assets, "Result inference assets mismatch")
    memory = receipt(run, worker.get("input_receipt"))
    need(filehash(memory) == worker.get("memory_receipt_sha256"), "Result memory receipt mismatch")
    from pathology_memory import verify_bundle

    verify_bundle(memory, plan["source_digest"])
    need(result.is_relative_to(worker_path.parent), "Result is outside worker output")
    name = result.relative_to(worker_path.parent).as_posix()
    need(
        worker.get("output_files", {}).get(name) == filehash(result),
        "Result was not produced by the model worker or changed after inference",
    )
    proof = dict(
        status="INFERENCE_BOUND", result_sha256=filehash(result), plan_sha256=decision["plan_sha256"]
    )
    if "trial_id" in worker:
        proof.update(trial_id=worker["trial_id"], worker_image=worker["worker_image"])
    return proof


def verify_manifest_result(run, manifest, errors):
    try:
        artifacts = manifest.get("artifacts", {})

        # A capture receipt or a self-declared completed flag is never enough.
        def ref(name):
            value = artifacts.get(name)
            need(isinstance(value, str) and value, "Missing result artifact: " + name)
            path = (Path(run) / value).resolve()
            need(path.is_relative_to(Path(run).resolve()), "Result artifact escapes run")
            return dict(path=value, sha256=filehash(path))

        worker_ref = ref("memory_worker")
        verify_result(run, ref("result"), worker_ref, DEFAULT_REGISTRY)
        worker_path = receipt(Path(run), worker_ref)
        worker = read(worker_path)
        products = ["prediction", "overlay"]
        if artifacts.get("report"):
            products.append("report")
        for name in products:
            artifact = receipt(Path(run), ref(name))
            need(artifact.is_relative_to(worker_path.parent), "Published artifact is outside worker output")
            relative = artifact.relative_to(worker_path.parent).as_posix()
            need(
                worker.get("output_files", {}).get(relative) == filehash(artifact),
                "Published artifact is not an unchanged model-worker product: " + name,
            )
    except (GateError, OSError, ValueError, KeyError, TypeError) as exc:
        errors.append("model_result: " + str(exc))


def verify_method(root, errors, manifest=None):
    try:
        decision = check(root, DEFAULT_REGISTRY, for_execution=False)
        if manifest is not None:
            frozen = read(Path(root) / "method_plan.frozen.json")
            plan = frozen["plan"]
            need(
                manifest.get("method_plan_sha256") == decision["plan_sha256"],
                "Manifest is not bound to the frozen method plan",
            )
            need(
                manifest.get("routing", {}).get("requested_endpoints")
                == [e["requested_finding"] for e in plan["endpoints"]],
                "Report endpoint scope differs from the frozen plan",
            )
            labels = manifest.get("inference", {}).get("actual_output_labels", [])
            need(
                all(e["output_label"] in labels for e in plan["endpoints"] if e["supported"]),
                "Report labels differ from the declared model labels",
            )
            model = receipt(Path(root), plan.get("inference_model"))
            inference = manifest.get("inference", {})
            need(
                inference.get("trained_artifact_sha256", inference.get("checkpoint_sha256"))
                == filehash(model),
                "Report model differs from frozen weights",
            )
            source_ref = manifest.get("artifacts", {}).get("source_record")
            if source_ref:
                need(
                    read(Path(root) / source_ref).get("slide_sha256") == plan["source_digest"],
                    "Frozen method plan belongs to a different source",
                )
            else:
                need(
                    manifest.get("source_digest") == plan["source_digest"],
                    "Report source differs from method plan",
                )
            if plan.get("task_intake") is not None:
                routed = require_task_intake(plan, root, legacy="harness_revision" not in plan)
                if routed["region_proposal_required"]:
                    from pathology_region_proposal import verify

                    arm = "full" if routed["region_proposal_full_review_required"] else "model_only"
                    verify(root, frozen, DEFAULT_REGISTRY, arm)
    except (GateError, OSError, ValueError, KeyError, TypeError, IndexError, ImportError) as e:
        errors.append("run_provenance: " + str(e))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("select-method", "Record independent method requirements before discovery"),
        ("decide-selection", "Record the user decision on the proposed model and complete label inventory"),
        ("report-prior-artifact", "Report an existing checkpoint, prior run, report or prediction and stop for user review"),
        ("decide-prior-artifact", "Record the user decision on using or excluding reported prior artifacts"),
        ("discover-checkpoint", "Authorize and optionally run checkpoint discovery"),
        ("record-checkpoint", "Record the checked checkpoint or why it falls short"),
        (
            "decide-checkpoint",
            "Legacy decision for an existing v2 compatible checkpoint; new routes require a proposal first",
        ),
        ("propose-adaptation", "Record an adaptation proposal, no-adaptation rationale or blocked search"),
        ("authorize-adaptation", "Record the user’s explicit authorization for the proposal"),
        ("decide-adaptation", "Record the post-proposal decision to use existing weights, keep searching or stop"),
        ("run-adaptation", "Run a fitting command only after adaptation is authorized"),
        (
            "record-adapted-checkpoint",
            "Verify coverage and evidence for the fitted checkpoint before acceptance",
        ),
        ("decide-adapted-checkpoint", "Record the user decision on the final fitted checkpoint"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--run-dir", type=Path, required=True)
        if name == "select-method":
            command.add_argument("--request", type=Path, required=True)
        if name in ("select-method", "record-checkpoint", "propose-adaptation", "record-adapted-checkpoint", "report-prior-artifact"):
            command.add_argument("--record", type=Path, required=True)
        decisions = {
            "decide-selection": ["approve", "stop"],
            "decide-prior-artifact": ["allow_prior_artifacts", "exclude_prior_artifacts", "stop"],
            "decide-checkpoint": ["use_existing", "research", "stop"],
            "decide-adaptation": [
                "use_existing",
                "decline_adaptation_and_use_existing",
                "keep_searching",
                "stop",
            ],
            "decide-adapted-checkpoint": ["use_adapted", "stop"],
        }
        if name in decisions:
            command.add_argument("--decision", choices=decisions[name], required=True)
        if name == "authorize-adaptation" or name in decisions:
            command.add_argument(
                "--approval",
                help=argparse.SUPPRESS,
            )
        if name in ("authorize-adaptation", "decide-adaptation", "decide-adapted-checkpoint"):
            command.add_argument(
                "--accept-limitation",
                action="append",
                default=[],
                help="Endpoint ID whose disclosed limitation the user accepts; repeat for each",
            )
        if name == "discover-checkpoint":
            command.add_argument(
                "lookup", nargs=argparse.REMAINDER, help="Optional discovery command after --"
            )
        if name == "run-adaptation":
            command.add_argument("training", nargs=argparse.REMAINDER, help="Fitting command after --")
    for command in [
        "freeze",
        "check",
        "assess",
        "publish",
        "init-history",
        "record-failure",
        "verify-result",
        "verify-region-proposal",
        "review-history",
    ]:
        q = sub.add_parser(command)
        q.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
        if command == "init-history":
            continue
        if command == "record-failure":
            q.add_argument("--record", type=Path, required=True)
            continue
        if command == "review-history":
            q.add_argument("--task-family", required=True)
            continue
        q.add_argument("--run-dir", type=Path, required=True)
        if command == "freeze":
            q.add_argument("--plan", type=Path, required=True)
        if command == "verify-result":
            q.add_argument("--result", required=True, help="Hash-bound result reference JSON")
            q.add_argument("--worker", required=True, help="Hash-bound worker reference JSON")
        if command == "verify-region-proposal":
            q.add_argument("--arm", choices=["model_only", "full", "plain"])
        if command == "publish":
            q.add_argument("--artifact", required=True)
            q.add_argument("--destination", type=Path, required=True)
    a = p.parse_args(argv)
    try:
        if a.command == "select-method":
            root = a.run_dir.resolve()
            request = a.request.resolve()
            need(request.is_relative_to(root), "Keep the task request inside the run directory")
            selection = read(a.record)
            need(isinstance(selection, dict), "Method selection must be an object")
            selection["task_intake"] = {
                "path": request.relative_to(root).as_posix(),
                "sha256": filehash(request),
            }
            result = record_method_route(root, "selection", selection)
        elif a.command == "discover-checkpoint":
            result = record_method_route(a.run_dir, "discovery", {})
            lookup = a.lookup[1:] if a.lookup[:1] == ["--"] else a.lookup
            if lookup:
                print(json.dumps(result), file=sys.stderr, flush=True)
                return subprocess.run(lookup, check=False).returncode
        elif a.command == "report-prior-artifact":
            result = record_method_route(a.run_dir, "prior_artifact", read(a.record))
        elif a.command == "record-checkpoint":
            result = record_method_route(a.run_dir, "checkpoint", read(a.record))
        elif a.command in (
            "decide-selection",
            "decide-prior-artifact",
            "decide-checkpoint",
            "decide-adaptation",
            "decide-adapted-checkpoint",
        ):
            need(
                not getattr(a, "approval", None),
                "--approval text is not accepted; authorization is verified from the user's transcript message",
            )
            stage = {
                "decide-selection": "selection_decision",
                "decide-prior-artifact": "prior_artifact_decision",
                "decide-checkpoint": "checkpoint_decision",
                "decide-adaptation": "adaptation_decision",
                "decide-adapted-checkpoint": "adapted_decision",
            }[a.command]
            result = record_method_route(
                a.run_dir,
                stage,
                dict(
                    decision=a.decision,
                    accepted_limitations=getattr(a, "accept_limitation", []),
                ),
            )
        elif a.command == "propose-adaptation":
            result = record_method_route(a.run_dir, "proposal", read(a.record))
        elif a.command == "authorize-adaptation":
            need(
                not getattr(a, "approval", None),
                "--approval text is not accepted; authorization is verified from the user's transcript message",
            )
            result = record_method_route(
                a.run_dir,
                "approval",
                {"accepted_limitations": a.accept_limitation},
            )
        elif a.command == "run-adaptation":
            result = require_adaptation_authorization(a.run_dir.resolve())
            training = a.training[1:] if a.training[:1] == ["--"] else a.training
            need(training, "Supply a fitting command after --")
            print(json.dumps(result), file=sys.stderr, flush=True)
            exit_code = subprocess.run(training, check=False).returncode
            if exit_code:
                return exit_code
            result = record_method_route(
                a.run_dir, "training_execution", {"command": training, "exit_code": 0}
            )
        elif a.command == "record-adapted-checkpoint":
            result = record_method_route(a.run_dir, "adapted_checkpoint", read(a.record))
        elif a.command == "init-history":
            initialize_history(a.registry)
            result = {"status": "INITIALIZED", "registry": str(a.registry)}
        elif a.command == "record-failure":
            result = record_failure(a.registry, read(a.record))
        elif a.command == "review-history":
            result = redacted_history(a.registry, a.task_family)
        elif a.command == "freeze":
            frozen = freeze(a.run_dir, a.plan, a.registry)
            result = {k: frozen[k] for k in ("schema_version", "frozen_at", "plan_sha256", "registry_head")}
        elif a.command == "verify-result":
            result = verify_result(a.run_dir, read(a.result), read(a.worker), a.registry)
        elif a.command == "verify-region-proposal":
            from pathology_region_proposal import verify

            check(a.run_dir, a.registry, for_execution=False)
            frozen = read(a.run_dir / "method_plan.frozen.json")
            routed = require_task_intake(frozen["plan"], a.run_dir)
            need(routed["region_proposal_required"], "The frozen intake does not route a region proposal")
            arm = a.arm or ("full" if routed["region_proposal_full_review_required"] else "model_only")
            result = verify(a.run_dir, frozen, a.registry, arm)
        elif a.command == "assess":
            result = improvement_summary(a.run_dir, a.registry)
        else:
            result = check(a.run_dir, a.registry, for_execution=a.command == "check")
            if a.command == "publish":
                from pathology_intake import verify_run

                require_publishable_route(a.run_dir)
                need(verify_run(a.run_dir) == 0, "Result provenance could not be verified")
                ref = read(a.run_dir / "publication_artifacts.json").get(a.artifact)
                source = receipt(a.run_dir, ref)
                # Never replace a historical final result.
                with source.open("rb") as src, a.destination.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                result["published"] = str(a.destination)
                result["improvement"] = improvement_summary(a.run_dir, a.registry)
        print(json.dumps(result, indent=2))
        return 0
    except (GateError, OSError, ValueError, KeyError, TypeError, IndexError, ImportError) as e:
        print(json.dumps({"status": "BLOCKED", "reason": str(e)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
