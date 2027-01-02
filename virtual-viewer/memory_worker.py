#!/usr/bin/env python3
"""Verify the frozen method and launch one disposable model trial."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness" / "scripts"))

from pathology_evidence import filehash, need, read, receipt
from pathology_trial import ASSET_TYPES, configured_image, execute
from pathology_worker_receipt import CURRENT_REVISION


def validate_model_assets(method, method_run, model, assets, roots):
    assets = [Path(path).resolve(strict=True) for path in assets]
    model = Path(model).resolve(strict=True)
    roots = [Path(path).resolve(strict=True) for path in roots]
    need(
        all(path.is_file() and path.suffix in ASSET_TYPES for path in assets),
        "Model assets must be explicit weight/config/code files",
    )
    need(model in assets, "Frozen inference model must be an explicit --model-asset")
    declared = method.get("inference_assets")
    if declared is not None:
        expected = {receipt(method_run, ref).resolve() for ref in declared}
        need(
            set(assets) == expected,
            "Model assets must exactly match the frozen plan's inference_assets",
        )
        need(not roots, "Declared inference assets do not use --model-root directories")
    return assets


def method_preflight(method_run, adapter, stage="experiment"):
    """Fail before reading captures or starting a model; use the live registry."""
    from pathology_method_gate import check, DEFAULT_REGISTRY, require_task_intake

    require_task_intake(read(method_run / "method_plan.frozen.json")["plan"], method_run)
    decision = {**check(method_run, DEFAULT_REGISTRY), "stage": stage}
    frozen = read(method_run / "method_plan.frozen.json")
    need(
        frozen["plan"].get("harness_revision") == CURRENT_REVISION,
        "Freeze a new method plan for the staged trial runner",
    )
    declared = receipt(method_run, frozen["plan"].get("inference_adapter"))
    need(filehash(adapter) == filehash(declared), "Adapter differs from the frozen method plan")
    return decision, frozen["plan"]["source_digest"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--method-run", type=Path, required=True, help="Frozen run plan.")
    parser.add_argument(
        "--method-stage",
        choices=["experiment", "release"],
        default="experiment",
        help="Record the intended stage. Final output is checked separately.",
    )
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model-asset", type=Path, action="append", default=[])
    parser.add_argument(
        "--model-root",
        type=Path,
        action="append",
        default=[],
        help="Explicit read-only model-code or model-data directory.",
    )
    parser.add_argument("--image", help="Local worker image ID (sha256:...)")
    parser.add_argument("--timeout", type=int, default=7200, help="Maximum trial duration in seconds")
    parser.add_argument("--cuda", action="store_true", help="Expose only the allocated GPU to this trial")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    adapter = args.adapter.resolve()
    output = args.output.resolve()
    method_run = args.method_run.resolve()
    decision, source = method_preflight(method_run, adapter, args.method_stage)
    method = read(method_run / "method_plan.frozen.json")["plan"]
    model = receipt(method_run, method["inference_model"])
    need(
        model.suffix in {".pth", ".pt", ".bin", ".ckpt", ".safetensors", ".npz"},
        "Inference model must be an explicit trained weight artifact",
    )
    need(adapter.is_file() and adapter.suffix == ".py", "Adapter must be a Python file")
    need(
        bundle.is_relative_to(method_run) and bundle != method_run,
        "Memory bundle must be retained inside the method run",
    )
    need(
        output.is_relative_to(method_run) and not output.is_relative_to(bundle),
        "Keep trial outputs inside the method run and outside the memory bundle",
    )
    assets = [path.resolve(strict=True) for path in args.model_asset]
    roots = [path.resolve(strict=True) for path in args.model_root]
    validate_model_assets(method, method_run, model, assets, roots)
    for root in roots:
        need(
            root.is_dir()
            and not any(
                path.is_relative_to(root) or root.is_relative_to(path)
                for path in (bundle, output, method_run)
            ),
            "Use dedicated model roots outside the method run",
        )
    image = configured_image(args.image)
    need(method.get("worker_image", image) == image, "Worker image differs from the frozen plan")
    arguments = args.args[1:] if args.args[:1] == ["--"] else args.args
    record = execute(
        image=image,
        bundle=bundle,
        output=output,
        adapter=adapter,
        model=model,
        assets=assets,
        roots=roots,
        source=source,
        decision=decision,
        method_run=method_run,
        arguments=arguments,
        cuda=args.cuda,
        timeout=args.timeout,
    )
    print(json.dumps(record))


if __name__ == "__main__":
    main()
