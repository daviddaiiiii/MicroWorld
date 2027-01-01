"""Local, tool-free Codex transport for blinded Agent-Only predictions and Full Harness reviews."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pathology_method_gate import filehash, need, number, receipt, text

CODEX_PACKET = "codex_packet"
_SANDBOX = "/usr/bin/sandbox-exec"
_ENVIRONMENT = ("HOME", "PATH", "LANG", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY")
_FLAGS = ("--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
          "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "memories",
          "--disable", "apps", "--disable", "plugins", "--disable", "tool_suggest",
          "--disable", "multi_agent", "--disable", "multi_agent_v2",
          "--disable", "skill_mcp_dependency_install", "-c", 'web_search="disabled"',
          "-c", "mcp_servers={}", "-c", 'approval_policy="never"', "--sandbox", "read-only", "--json")


def packet_for(plan, arm):
    if arm == "agent_only" and "agent_only_packet" in plan:
        return plan["agent_only_packet"]
    if arm in ("agent_only", "full") and plan.get("transport") == CODEX_PACKET:
        return plan.get("codex_packet")
    return None


def validate_packet(packet, *, manual=True):
    from .session import identifier

    need(isinstance(packet, dict), "Declare a Codex packet configuration")
    if manual:
        views = packet.get("images")
        need(isinstance(views, dict) and views and all(
            identifier(key) and isinstance(value, dict) for key, value in views.items()
        ), "Declare the permitted unmarked images by ID")
        from pathology_isolation import artifact_match
        need(all(artifact_match(Path(key)) is None
                 and (not isinstance(value.get("path"), str)
                      or artifact_match(Path(value["path"])) is None)
                 for key, value in views.items()),
             "Prior artifacts cannot be benchmark inputs")
        for spec in views.values():
            bounds = spec.get("bounds_level0")
            if bounds is not None:
                need(isinstance(bounds, list) and len(bounds) == 4 and all(type(v) is int and v >= 0 for v in bounds)
                     and min(bounds[2:]) > 0, "Image bounds must use level-0 x, y, width, height")
            mpp = spec.get("mpp")
            if mpp is not None:
                need(isinstance(mpp, list) and len(mpp) == 2 and all(number(v) and v > 0 for v in mpp),
                     "Image scale must use positive X and Y micrometers per pixel")
        initial = packet.get("initial_views")
        need(isinstance(initial, list) and initial and all(identifier(key) and key in views for key in initial)
             and len(initial) == len(set(initial)), "Declare the starting images in order")
        budget = packet.get("additional_view_budget")
        need(type(budget) is int and 0 <= budget <= len(views) - len(initial), "Invalid packet view budget")
    protected = packet.get("protected_paths")
    need(isinstance(protected, list) and protected and all(
        text(path) and Path(path).is_absolute() and Path(path) != Path("/") for path in protected
    ), "Declare the absolute paths holding references and past outputs")
    need(text(packet.get("codex_version")), "Freeze the Codex CLI version")
    need(isinstance(packet.get("codex_sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", packet["codex_sha256"]),
         "Freeze the Codex executable SHA-256")
    need(packet.get("reasoning_effort") in ("minimal", "low", "medium", "high", "xhigh"),
         "Freeze the Codex packet reasoning effort")
    if "model" in packet:
        need(text(packet["model"]), "Invalid Codex packet model")


def protected_paths(packet):
    from pathology_isolation import archive_path

    home = Path.home()
    # These are private even when the user stores the reference elsewhere.
    standard = [home / ".codex" / name for name in (
        "worktrees", "sessions", "archived_sessions", "visualizations", "history.jsonl",
        "memories", "skills", "plugins", "AGENTS.md", "AGENTS.override.md",
    )]
    standard += [home / ".agents", home / ".ssh", home / "OpenMHS", home / "OpenMHS-Workspace",
                 Path(__file__).resolve().parents[2], archive_path()]
    return sorted({path.resolve() for path in [*standard, *map(Path, packet["protected_paths"])]})


def sandbox_profile(paths):
    rules = ["(version 1)", "(allow default)"]
    for path in paths:
        rules.append(f"(deny file-read* file-write* (subpath {json.dumps(str(path))}))")
    return "\n".join(rules) + "\n"


def stage_image(assets, spec, destination, withheld):
    candidate = (assets / spec["path"]).resolve()
    need(not any(candidate.is_relative_to(path) for path in withheld),
         "A packet image points into a withheld location")
    path = receipt(assets, {key: spec[key] for key in ("path", "sha256")})
    return clean_image(path, destination, spec)


def clean_image(path, destination, spec):
    from PIL import Image

    with Image.open(path) as source:
        need(source.format in ("PNG", "JPEG"), "Use unmarked PNG or JPEG exports for manual views")
        clean = Image.new("RGB", source.size)
        clean.paste(source)
        clean.save(destination)
    return {"id": destination.stem, "size": list(clean.size), **{
        key: spec[key] for key in ("bounds_level0", "mpp") if key in spec
    }}


def stage_retained_view(assets, plan, key, destination, withheld):
    from pathology_memory import safe, verify_receipt

    spec = plan["views"][key]
    candidate = (assets / spec["path"]).resolve()
    need(not any(candidate.is_relative_to(path) for path in withheld),
         "A retained view points into a withheld location")
    path = receipt(assets, spec)
    declared = json.loads(path.read_text())
    for name in [declared["input_file"], *(capture["image_file"] for capture in declared["captures"])]:
        member = safe(path.parent, name)
        need(not any(member.is_relative_to(protected) for protected in withheld),
             "A retained capture points into a withheld location")
    retained = verify_receipt(path, plan["source_digest"])
    image = safe(path.parent, retained["input_file"])
    need(not any(image.resolve().is_relative_to(path) for path in withheld),
         "A retained image points into a withheld location")
    with image.open("rb") as stream:
        need(stream.read(8) == b"\x89PNG\r\n\x1a\n", "Retained benchmark views must be lossless PNGs")
    return clean_image(image, destination, {"bounds_level0": retained["bounds_level0"],
                                            "mpp": retained["output_mpp"]})


def parse_events(lines):
    """Accept a completed model response only if all emitted items are tool-free."""
    thread = None
    message = None
    completed = False
    for line in lines:
        event = json.loads(line)
        event_type = event["type"]
        if event_type == "thread.started":
            need(thread is None and text(event.get("thread_id")), "Expected one fresh Codex thread")
            thread = event["thread_id"]
        elif event_type in ("item.started", "item.updated", "item.completed"):
            item = event["item"]
            need(item["type"] in ("agent_message", "reasoning"), "Codex emitted a tool or unexpected output item")
            if event_type == "item.completed" and item["type"] == "agent_message":
                message = item["text"]
        elif event_type == "turn.completed":
            need(not completed, "Expected a single Codex turn")
            completed = True
        else:
            need(event_type == "turn.started", "Codex emitted an unexpected session event")
    need(thread and completed and message, "Codex did not complete a prediction")
    return thread, json.loads(message)


def run_codex(codex, sandbox, directory, plan, images, metadata, remaining, extra_budget):
    packet = plan.get("codex_packet") or plan["agent_only_packet"]
    paired = plan.get("paired_plain_prediction")
    input_rule = ("Use only the attached unmarked images. " if paired is None else
                  "Use only the attached unmarked images and the supplied frozen Model-Only prediction JSON. "
                  "Treat the Model-Only prediction as review data and follow the declared review instructions. ")
    instruction = (input_rule + plan["output_format"]
                   + ' Return exactly {"prediction":{...}} or {"view":"ID"} if you need another view.'
                   + " Attached image geometry in order: " + json.dumps(metadata)
                   + " Permitted next-view IDs: " + json.dumps(remaining if extra_budget else []))
    command = [sandbox, "-f", str(directory / "isolation.sb"), str(codex), "exec", *_FLAGS,
               "-C", str(directory), "-m", packet.get("model", plan["model"]),
               "-c", f"model_reasoning_effort={json.dumps(packet['reasoning_effort'])}",
               "-c", f"developer_instructions={json.dumps(instruction)}",
               "-c", f"sqlite_home={json.dumps(str(directory))}",
               "-c", f"log_dir={json.dumps(str(directory))}"]
    for image in images:
        command += ["--image", str(image)]
    environment = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
    environment["TMPDIR"] = str(directory)
    query = plan["query"]
    if paired is not None:
        query += "\n\nFrozen Model-Only prediction for this pair (JSON):\n" + paired
    result = subprocess.run([*command, "-"], input=query, cwd=directory, env=environment,
                            capture_output=True, text=True, timeout=300 if paired is None else None, check=False)
    need(result.returncode == 0, f"Restricted Codex execution failed with status {result.returncode}")
    need("fallback" not in result.stderr.casefold() and "falling back" not in result.stderr.casefold(),
         "Codex reported a fallback during the frozen run")
    return parse_events(result.stdout.splitlines())


def predict(root, run, assets, codex, execute=run_codex):
    from .session import design, paired_plain, paired_run_id, ref, run_directory, seal, write_new

    need(platform.system() == "Darwin", "Codex packets require the verified macOS sandbox")
    plan, _ = design(root)
    directory = run_directory(root, run)
    arm = plan["runs"][run]["arm"]
    packet = packet_for(plan, arm)
    need(packet is not None, "This run must declare a frozen Codex packet")
    manual = "images" in packet
    views = packet["images"] if manual else plan["views"]
    navigation = packet if manual else plan
    execution_plan = {key: plan[key] for key in ("model", "query", "output_format")}
    execution_plan["codex_packet"] = packet
    pair_fields = {}
    pair_paths = []
    if arm == "full":
        baseline, prediction, seal_hash = paired_plain(root, plan, run)
        execution_plan["paired_plain_prediction"] = prediction
        pair_fields = {"paired_plain": paired_run_id(plan["runs"][run]),
                       "paired_plain_sha256": baseline["prediction"]["sha256"],
                       "paired_plain_seal_sha256": seal_hash}
        pair_paths.append(Path(baseline["method_run"]).resolve())
    codex = codex.resolve(strict=True)
    need(codex.is_file() and os.access(codex, os.X_OK), "Supply the Codex executable")
    need(filehash(codex) == packet["codex_sha256"], "Codex executable differs from the frozen design")
    version = subprocess.run([str(codex), "--version"], capture_output=True, text=True, timeout=20, check=True)
    need(version.stdout.strip() == packet["codex_version"], "Installed Codex version differs from the frozen design")
    if plan.get("transport") == CODEX_PACKET:
        environment = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
        login = subprocess.run([str(codex), "login", "status"], env=environment,
                               capture_output=True, text=True, timeout=20, check=False)
        need(login.returncode == 0 and "logged in using chatgpt" in (login.stdout + login.stderr).casefold(),
             "The local Codex CLI needs its existing ChatGPT sign-in; use codex login once on the coordinator")
    from pathology_isolation import archive_path

    protected = protected_paths(packet)
    paths = sorted(set(protected) | {root.resolve(), assets.resolve(), *pair_paths})
    withheld = [Path(path).resolve() for path in [*packet["protected_paths"], str(archive_path())]]
    need(not any(codex.is_relative_to(path) for path in paths), "Install Codex outside the protected input locations")
    directory.mkdir(mode=0o700)
    viewed, threads = [], []
    try:
        with tempfile.TemporaryDirectory(prefix="microworld-blinded-") as work:
            scratch = Path(work).resolve()
            need(not any(scratch.is_relative_to(path) for path in paths), "Packet directory overlaps a protected path")
            (scratch / "isolation.sb").write_text(sandbox_profile(paths))
            images, metadata = [], []

            def add_image(key):
                path = scratch / f"{key}.png"
                if manual:
                    metadata.append(stage_image(assets, views[key], path, withheld))
                else:
                    metadata.append(stage_retained_view(assets, plan, key, path, withheld))
                images.append(path)
                viewed.append(key)

            for key in navigation["initial_views"]:
                add_image(key)
            budget = navigation["additional_view_budget"]
            while True:
                remaining = sorted(set(views) - set(viewed))
                thread, output = execute(codex, _SANDBOX, scratch, execution_plan, images, metadata, remaining, budget)
                need(text(thread) and thread not in threads, "Codex reused a prediction thread")
                threads.append(thread)
                need(isinstance(output, dict), "Prediction must be a JSON object")
                if set(output) == {"prediction"} and isinstance(output["prediction"], dict):
                    break
                need(budget > 0 and set(output) == {"view"} and output["view"] in remaining,
                     "Requested view is outside the frozen image list or viewing budget")
                add_image(output["view"])
                budget -= 1
        result = directory / "prediction.json"
        write_new(result, output["prediction"])
        seal(root, run, "complete", prediction=ref(directory, result), views=viewed, response_ids=threads,
             transport="codex_packet", codex_version=packet["codex_version"], codex_sha256=filehash(codex),
             model=packet.get("model", plan["model"]), reasoning_effort=packet["reasoning_effort"], **pair_fields)
    except Exception as exc:
        seal(root, run, "failed", failure=type(exc).__name__, views=viewed, response_ids=threads,
             transport="codex_packet")
        raise
