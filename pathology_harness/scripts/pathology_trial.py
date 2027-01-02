"""Disposable, unprivileged model trials with staged, read-only inputs."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from uuid import uuid4

from pathology_evidence import filehash, need, read, write_new
from pathology_memory import safe, verify_bundle

from pathology_worker_receipt import IMAGE_ID, ISOLATION

ASSET_TYPES = {".pth", ".pt", ".bin", ".ckpt", ".safetensors", ".npz", ".json", ".yaml", ".py"}
OUTPUT = "/trial/output"
INPUT = "/trial/input"
RECEIPT = "memory_worker.json"

# This bootstrap executes inside the trial. The coordinator alone writes receipts.
BOOTSTRAP = """
import json, os, runpy, sys
from pathlib import Path
if os.geteuid() == 0 or os.getegid() == 0:
    raise RuntimeError("Trial must be unprivileged")
if any(line.split()[0] != "lo" for line in Path("/proc/net/route").read_text().splitlines()[1:]):
    raise RuntimeError("Unexpected trial network route")
routes = Path("/proc/net/ipv6_route")
if routes.exists() and any(line.split()[-1] != "lo" for line in routes.read_text().splitlines()):
    raise RuntimeError("Unexpected trial IPv6 route")
config = json.loads(sys.argv[1])
if config["cuda"]:
    import torch
    torch.ones(1, device="cuda").sum().item()
sys.path[:0] = config["imports"]
sys.argv = config["argv"]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def configured_image(explicit=None):
    """Select a preinstalled, content-addressed runtime. Never pull during a run."""
    image = explicit or os.environ.get("MICROWORLD_WORKER_IMAGE")
    if not image:
        config = Path("runtime/microworld-pathology/runtime.local.json")
        if config.is_file():
            image = read(config).get("worker_image")
    need(
        isinstance(image, str) and IMAGE_ID.fullmatch(image),
        "Configure a verified local worker image ID (sha256:...) before running a trial",
    )
    return image


def stage_memory(bundle, destination, source):
    """Copy only receipt members and verify the staged copy before launch."""
    index = verify_bundle(bundle / "receipt.json", source)
    paths = {"receipt.json"}
    records = [index]
    if index.get("kind") == "tile_bag":
        records = []
        for tile in index["tiles"]:
            paths.add(tile["receipt_file"])
            records.append(read(safe(bundle, tile["receipt_file"])))
    for record in records:
        paths.add(record["input_file"])
        paths.update(cap["image_file"] for cap in record["captures"])
    for name in sorted(paths):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(safe(bundle, name), target)
    verified = verify_bundle(destination / "receipt.json", source)
    need(
        verified == index and filehash(destination / "receipt.json") == filehash(bundle / "receipt.json"),
        "Memory changed during preparation",
    )
    return "receipt.json" if index.get("kind") == "tile_bag" else index["input_file"]


def stage_assets(destination, adapter, assets, roots):
    """Preserve sibling imports without granting access to entire parent directories."""
    imports = []
    staged = {}
    for number, root in enumerate(roots):
        folder = destination / "roots" / str(number)
        imports.append(f"{INPUT}/{folder.relative_to(destination)}")
        for path in root.rglob("*"):
            need(not path.is_symlink(), "Model roots cannot contain symbolic links")
            if path.is_dir():
                continue
            need(path.is_file() and path.suffix in ASSET_TYPES, "Model roots must contain only model assets")
            target = folder / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    parents = {}
    for path in [adapter, *assets]:
        if path.parent not in parents:
            folder = destination / "assets" / str(len(parents))
            folder.mkdir(parents=True)
            parents[path.parent] = folder
            imports.append(f"{INPUT}/{folder.relative_to(destination)}")
        target = parents[path.parent] / path.name
        shutil.copyfile(path, target)
        staged[path] = target
    return staged, imports


def trial_command(name, image, inputs, outputs, config, uid, gid, gpu):
    need(uid > 0 and gid > 0, "Trial must use an unprivileged identity")
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--init",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        f"{uid}:{gid}",
        "--workdir",
        OUTPUT,
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,mode=1777",
        "--env",
        "HOME=/tmp",
        "--env",
        "TMPDIR=/tmp",
        "--env",
        "XDG_CACHE_HOME=/tmp/cache",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--entrypoint",
        "python3",
    ]
    for path, target, mode in ((inputs, INPUT, ",readonly"), (outputs, OUTPUT, "")):
        need("," not in str(path), "Invalid trial staging location")
        command.extend(["--mount", f"type=bind,src={path},dst={target}{mode}"])
    if gpu is not None:
        need(re.fullmatch(r"[0-9]+", gpu), "Allocate one GPU for this trial")
        command.extend(["--gpus", f"device={gpu}", "--env", "CUDA_VISIBLE_DEVICES=0"])
    return [*command, image, "-I", "-B", "-c", BOOTSTRAP, json.dumps(config)]


def collect_outputs(folder):
    products = {}
    for path in sorted(folder.rglob("*")):
        need(not path.is_symlink(), "Trial outputs cannot be symlinks")
        if path.is_dir():
            continue
        need(
            path.is_file() and path.stat().st_nlink == 1 and path.name != RECEIPT,
            "Trial outputs must be regular files with no reserved receipt names",
        )
        products[path.relative_to(folder).as_posix()] = filehash(path)
    need(products, "The trial produced no files")
    return products


def execute(
    *,
    image,
    bundle,
    output,
    adapter,
    model,
    assets,
    roots,
    source,
    decision,
    method_run,
    arguments,
    cuda=False,
    timeout=7200,
):
    """Stage, run and publish one trial. Never expose the original run directory."""
    need(not output.exists(), "Use a new output directory")
    need(timeout > 0, "Trial timeout must be positive")
    gpu = os.environ.get("CUDA_VISIBLE_DEVICES", "") if cuda else None
    uid = os.getuid() or 65534
    gid = os.getgid() or 65534
    name = "microworld-" + uuid4().hex
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".trial-", dir=output.parent) as scratch:
        folder = Path(scratch).resolve()
        inputs, outputs = folder / "input", folder / "output"
        inputs.mkdir()
        outputs.mkdir()
        if os.geteuid() == 0:
            os.chown(outputs, uid, gid)
        input_file = stage_memory(bundle, inputs / "memory", source)
        staged, imports = stage_assets(inputs, adapter, assets, roots)
        for path in inputs.rglob("*"):
            path.chmod(0o555 if path.is_dir() else 0o444)
        adapter_sha = filehash(staged[adapter])
        model_sha = filehash(staged[model])
        need(
            adapter_sha == filehash(adapter) and model_sha == filehash(model),
            "Model or adapter changed during preparation",
        )
        config = {
            "imports": imports,
            "cuda": cuda,
            "argv": [
                f"{INPUT}/{staged[adapter].relative_to(inputs)}",
                "--memory-input",
                f"{INPUT}/memory/{input_file}",
                "--memory-receipt",
                f"{INPUT}/memory/receipt.json",
                "--output",
                OUTPUT,
                *arguments,
            ],
        }
        command = trial_command(name, image, inputs, outputs, config, uid, gid, gpu)
        try:
            process = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False
            )
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20, check=False)
            raise
        need(
            process.returncode == 0,
            f"Trial failed (exit {process.returncode}): " + process.stderr[-2048:].decode(errors="replace"),
        )
        products = collect_outputs(outputs)
        input_sha = filehash(inputs / "memory/receipt.json")
        record = {
            "isolation": ISOLATION,
            "trial_id": name,
            "worker_image": image,
            "uid": uid,
            "gid": gid,
            "read_only_inputs": True,
            "network_access": False,
            "completed": True,
            "cuda_initialized": cuda,
            "method_gate": decision,
            "source_digest": source,
            "adapter_sha256": adapter_sha,
            "inference_model_sha256": model_sha,
            "inference_asset_sha256": sorted({filehash(path) for path in assets}),
            "memory_receipt_sha256": input_sha,
            "input_receipt": {
                "path": str((bundle / "receipt.json").relative_to(method_run)),
                "sha256": input_sha,
            },
            "output_files": products,
        }
        write_new(outputs / RECEIPT, record)
        need(not output.exists(), "Output already exists")
        outputs.rename(output)
        return record
