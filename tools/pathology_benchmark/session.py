"""Run fresh virtual-slide benchmark sessions with an input-only model interface."""
from __future__ import annotations

import argparse
from base64 import b64encode
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TOOLS_DIR = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(TOOLS_DIR))

from pathology_method_gate import (DEFAULT_REGISTRY, digest, filehash, need, read,
                                   receipt, require_task_intake, text, verify_result, write_new)

DESIGN = "benchmark.frozen.json"
SEAL = "sealed.json"
ARMS = ("agent_only", "plain", "full")
API_KEY = "api_key"
CHATGPT = "chatgpt_subscription"
CHATGPT_TOKEN = "OPENMHS_CHATGPT_ACCESS_TOKEN"
VIEW_NAMESPACE = "benchmark_views"


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value) is not None


def ref(root, path):
    return {"path": path.relative_to(root).as_posix(), "sha256": filehash(path)}


def init(root, plan):
    need(isinstance(plan, dict) and plan.get("schema_version") == 1, "Expected benchmark schema version 1")
    for field in ("query", "source_digest", "model", "output_format"):
        need(text(plan.get(field)), f"Benchmark needs {field}")
    runs = plan.get("runs")
    need(isinstance(runs, dict) and runs, "Declare every benchmark run before starting")
    paired = []
    for run, spec in runs.items():
        need(identifier(run) and isinstance(spec, dict) and spec.get("arm") in ARMS,
             "Invalid benchmark run or arm")
        if spec["arm"] == "full":
            baseline = spec.get("paired_plain")
            need(identifier(baseline) and isinstance(runs.get(baseline), dict)
                 and runs[baseline].get("arm") == "plain", "Full needs its own declared Plain baseline")
            paired.append(baseline)
    need(len(paired) == len(set(paired)), "Use a distinct Plain baseline slot for each Full run")
    manual = "agent_only_packet" in plan
    if manual:
        from pathology_benchmark.packet import validate_packet

        need(any(spec["arm"] == "agent_only" for spec in runs.values()), "Manual packets need an Agent-Only run")
        validate_packet(plan["agent_only_packet"])
    managed = not manual or any(spec["arm"] == "full" for spec in runs.values())
    if managed:
        views = plan.get("views")
        initial = plan.get("initial_views")
        need(isinstance(views, dict) and all(identifier(key) and isinstance(value, dict)
                                            for key, value in views.items()), "Invalid retained-view allowlist")
        need(isinstance(initial, list) and initial and all(identifier(key) and key in views for key in initial)
             and len(set(initial)) == len(initial), "Declare the starting views")
        budget = plan.get("additional_view_budget")
        need(type(budget) is int and 0 <= budget <= len(views) - len(initial), "Invalid frozen navigation budget")
    transport = plan.get("transport", API_KEY)
    need(transport in (API_KEY, CHATGPT), "Unknown benchmark model transport")
    if managed and transport == CHATGPT:
        need("max_output_tokens" not in plan, "ChatGPT plan usage does not support max_output_tokens")
    elif managed:
        need(type(plan.get("max_output_tokens")) is int and plan["max_output_tokens"] > 0,
             "Declare the per-response token budget")
    need(plan.get("reasoning_effort") in (None, "minimal", "low", "medium", "high", "xhigh"),
         "Invalid reasoning effort")
    frozen = {"plan": plan, "sha256": digest(plan), "launcher_sha256": filehash(__file__)}
    if manual:
        frozen["packet_launcher_sha256"] = filehash(Path(__file__).with_name("packet.py"))
    root.mkdir(mode=0o700, exist_ok=False)
    write_new(root / DESIGN, frozen)


def design(root):
    frozen = read(root / DESIGN)
    need(digest(frozen["plan"]) == frozen["sha256"], "Frozen benchmark changed")
    need(frozen["launcher_sha256"] == filehash(__file__), "Benchmark launcher changed after freeze")
    if "agent_only_packet" in frozen["plan"]:
        need(frozen["packet_launcher_sha256"] == filehash(Path(__file__).with_name("packet.py")),
             "Agent-Only packet launcher changed after freeze")
    return frozen["plan"], frozen["sha256"]


def run_directory(root, run):
    plan, _ = design(root)
    need(identifier(run) and run in plan["runs"], "Unknown benchmark run")
    return root / run


def read_seal(root, run):
    directory = run_directory(root, run)
    value = read(directory / SEAL)
    plan, sha = design(root)
    need(value["design_sha256"] == sha and value["run"] == run and value["arm"] == plan["runs"][run]["arm"],
         "Prediction seal belongs to a different benchmark run")
    need(value.get("status") in ("complete", "failed"), "Prediction session remains open")
    if value["status"] == "complete":
        receipt(directory, value.get("prediction"))
    return value


def seal(root, run, status, **fields):
    plan, sha = design(root)
    directory = run_directory(root, run)
    write_new(directory / SEAL, {"run": run, "arm": plan["runs"][run]["arm"],
                                 "design_sha256": sha, "status": status, **fields})


def seal_plain(root, run, method_run, prediction, worker, registry):
    """Accept a JSON prediction generated by this run's isolated worker."""
    plan, sha = design(root)
    directory = run_directory(root, run)
    need(plan["runs"][run]["arm"] == "plain", "This run is not the Plain Harness baseline")
    frozen = read(method_run / "method_plan.frozen.json")
    method = frozen["plan"]
    need(method.get("benchmark_session") == {"design_sha256": sha, "run": run}
         and method["source_digest"] == plan["source_digest"] and method["query"] == plan["query"],
         "Plain model must be frozen for this benchmark run and query")
    proof = verify_result(method_run, prediction, worker, registry)
    routed = require_task_intake(method, method_run)
    if routed["region_proposal_required"]:
        from pathology_region_proposal import verify

        proof["plain_region_sha256"] = verify(method_run, frozen, registry, "plain")["plain_sha256"]
    value = read(receipt(method_run, prediction))
    directory.mkdir(mode=0o700)
    write_new(directory / "prediction.json", value)
    seal(root, run, "complete", prediction=ref(directory, directory / "prediction.json"),
         worker_result=proof, method_run=str(method_run.resolve()))


def view(assets, plan, key):
    from pathology_memory import safe, verify_receipt

    path = receipt(assets, plan["views"][key])
    retained = verify_receipt(path, plan["source_digest"])
    image = safe(path.parent, retained["input_file"]).read_bytes()
    need(image.startswith(b"\x89PNG\r\n\x1a\n"), "Retained benchmark views must be lossless PNGs")
    geometry = {name: retained[name] for name in ("bounds_level0", "output_mpp", "output_size")}
    return [{"type": "input_text", "text": json.dumps({"view": key, **geometry})},
            {"type": "input_image", "image_url": "data:image/png;base64," + b64encode(image).decode(),
             "detail": "high"}]


def credential(transport):
    variable = CHATGPT_TOKEN if transport == CHATGPT else "OPENAI_API_KEY"
    token = os.environ.get(variable)
    message = ("Sign in with ChatGPT using predict --chatgpt-devkit before starting this run"
               if transport == CHATGPT else "The trusted benchmark launcher needs OPENAI_API_KEY")
    need(token, message)
    return token


def completed_stream(stream):
    """Consume an SSE response only through its terminal completion event."""
    data = []
    for line in stream:
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        if line or not data:
            continue
        message = b"\n".join(data)
        data.clear()
        if message == b"[DONE]":
            break
        event = json.loads(message)
        event_type = event.get("type")
        if event_type == "response.completed":
            return event["response"]
        if event_type in ("error", "response.failed", "response.incomplete"):
            error = event.get("response", {}).get("error") or event
            code = error.get("code")
            suffix = f" ({code})" if identifier(code) else ""
            raise ValueError(f"ChatGPT plan response ended with {event_type}{suffix}")
    raise ValueError("ChatGPT plan response ended before response.completed")


def request_model(payload, transport):
    token = credential(transport)
    streaming = transport == CHATGPT
    request = Request("https://api.openai.com/v1/responses", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json",
                               "Accept": "text/event-stream" if streaming else "application/json"}, method="POST")
    request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urlopen(request, timeout=240) as response:
            return completed_stream(response) if streaming else json.load(response)
    except HTTPError as exc:
        try:
            data = json.loads(exc.read(16384))
            code = data.get("error", {}).get("code")
        except (ValueError, AttributeError):
            code = None
        suffix = f" ({code})" if identifier(code) else ""
        provider = "ChatGPT plan" if streaming else "OpenAI API"
        raise ValueError(f"{provider} returned HTTP {exc.code}{suffix}") from None


def predict(root, run, assets, send=None):
    """Start with a new model input. Expose only the captured-view function."""
    plan, _ = design(root)
    directory = run_directory(root, run)
    spec = plan["runs"][run]
    need(spec["arm"] in ("agent_only", "full"), "Plain predictions must come from an isolated worker")
    need(spec["arm"] != "agent_only" or "agent_only_packet" not in plan,
         "This benchmark must use predict --codex-executable for Agent-Only")
    transport = plan.get("transport", API_KEY)
    if send is None:
        credential(transport)

        def send(payload):
            return request_model(payload, transport)

    inputs = [{"role": "developer", "content": "Return the prediction as JSON. " + plan["output_format"]},
              {"role": "user", "content": plan["query"]}]
    if spec["arm"] == "full":
        paired = spec["paired_plain"]
        baseline = read_seal(root, paired)
        need(baseline["status"] == "complete", "The paired Plain result must be sealed first")
        path = receipt(run_directory(root, paired), baseline["prediction"])
        inputs.append({"role": "user", "content": "Frozen Plain prediction for this pair:\n" + path.read_text()})
    seen = set(plan["initial_views"])
    for key in plan["initial_views"]:
        inputs.append({"role": "user", "content": view(assets, plan, key)})
    budget = plan["additional_view_budget"]
    reads = list(plan["initial_views"])
    directory.mkdir(mode=0o700)
    options = {"model": plan["model"], "store": False, "text": {"format": {"type": "json_object"}},
               "parallel_tool_calls": False}
    if transport == CHATGPT:
        options["stream"] = True
    else:
        options["max_output_tokens"] = plan["max_output_tokens"]
    if plan.get("reasoning_effort"):
        options["reasoning"] = {"effort": plan["reasoning_effort"]}
        options["include"] = ["reasoning.encrypted_content"]
    call_ids = []
    try:
        while True:
            remaining = sorted(set(plan["views"]) - seen)
            tools = []
            if budget and remaining:
                get_view = {"type": "function", "name": "get_view", "strict": True,
                            "description": "Open another retained unmarked field by ID.",
                            "parameters": {"type": "object", "properties": {
                                "id": {"type": "string", "enum": remaining}},
                                "required": ["id"], "additionalProperties": False}}
                if transport == CHATGPT:
                    tools.append({"type": "namespace", "name": VIEW_NAMESPACE,
                                  "description": "Only unmarked benchmark views.", "tools": [get_view]})
                else:
                    tools.append(get_view)
            response = send({**options, "input": list(inputs), "tools": tools})
            need(response.get("status") == "completed" and response.get("model") == plan["model"]
                 and text(response.get("id")) and response["id"] not in call_ids,
                 "The provider must return a distinct completed response from the frozen model")
            call_ids.append(response["id"])
            output = response["output"]
            calls = [item for item in output if item["type"] == "function_call"]
            if not calls:
                content = [item["text"] for message in output if message["type"] == "message"
                           for item in message["content"] if item["type"] == "output_text"]
                prediction = json.loads("".join(content))
                need(isinstance(prediction, dict), "Prediction must be a JSON object")
                write_new(directory / "prediction.json", prediction)
                seal(root, run, "complete", prediction=ref(directory, directory / "prediction.json"),
                     response_ids=call_ids, views=reads)
                return
            namespace = VIEW_NAMESPACE if transport == CHATGPT else None
            need(len(calls) == 1 and tools and calls[0]["name"] == "get_view"
                 and (calls[0].get("namespace") or None) == namespace,
                 "Only the frozen retained-image tool is available")
            arguments = json.loads(calls[0]["arguments"])
            need(isinstance(arguments, dict) and set(arguments) == {"id"}
                 and arguments["id"] in remaining, "Requested view is outside the frozen allowlist")
            key = arguments["id"]
            seen.add(key)
            reads.append(key)
            budget -= 1
            inputs.extend(output)
            inputs.append({"type": "function_call_output", "call_id": calls[0]["call_id"],
                           "output": f"Retained view {key} is attached in the next message."})
            inputs.append({"role": "user", "content": view(assets, plan, key)})
    except Exception as exc:
        seal(root, run, "failed", failure=type(exc).__name__, response_ids=call_ids, views=reads)
        raise


def fail(root, run, reason):
    """Close an interrupted slot with its failure recorded and no prediction."""
    need(text(reason), "Record the failure")
    directory = run_directory(root, run)
    directory.mkdir(mode=0o700, exist_ok=True)
    seal(root, run, "failed", failure=reason)


def verify_full_regions(plan, seals, registry):
    """Keep domain completion checks separate from the model session seal."""
    for run, spec in plan["runs"].items():
        full = seals[run]
        if spec["arm"] != "full" or full["status"] != "complete":
            continue
        baseline = seals[spec["paired_plain"]]
        if "plain_region_sha256" not in baseline["worker_result"]:
            continue
        from pathology_region_proposal import FULL_RECORD, verify

        method_run = Path(baseline["method_run"])
        frozen = read(method_run / "method_plan.frozen.json")
        reviewed = read(method_run / FULL_RECORD)
        need(reviewed.get("benchmark_review_sha256") == full["prediction"]["sha256"],
             "Full Harness region review must bind this session's frozen response")
        verified = verify(method_run, frozen, registry, "full")
        need(verified["plain_sha256"] == baseline["worker_result"]["plain_region_sha256"],
             "Full Harness used a different Plain baseline")


def verify_study_snapshot(root, plan, sha, registry):
    """Build the audit record for an explicitly requested sealed study."""
    seals = {run: read_seal(root, run) for run in plan["runs"]}
    completed = [entry for entry in seals.values() if entry["status"] == "complete"]
    need(completed, "A sealed-study audit needs at least one completed prediction")
    response_ids = [response for entry in seals.values() for response in entry.get("response_ids", [])]
    need(len(response_ids) == len(set(response_ids)), "Prediction sessions reused a model response")
    if "agent_only_packet" in plan:
        need(all(entry["arm"] != "agent_only" or entry.get("transport") == "codex_packet" for entry in completed),
             "Agent-Only prediction was not sealed by the packet runner")
    verify_full_regions(plan, seals, registry)
    return {"design_sha256": sha, "runs": {run: filehash(root / run / SEAL) for run in seals}}


def release_reference(root, reference, destination, registry=DEFAULT_REGISTRY, *, verify_sealed_study=False):
    """Copy the reference for scoring independently of prediction status."""
    plan, sha = design(root)
    if "agent_only_packet" in plan:
        from pathology_benchmark.packet import protected_paths

        need(any(reference.resolve().is_relative_to(path) for path in protected_paths(plan["agent_only_packet"])),
             "Reference location was not protected by the packet design")
    need(not destination.resolve().is_relative_to(root.resolve()),
         "References belong in a separate evaluation directory")
    snapshot = verify_study_snapshot(root, plan, sha, registry) if verify_sealed_study else None
    # Reserve the destination so a concurrent release cannot replace it.
    destination.mkdir(mode=0o700, exist_ok=False)
    try:
        with tempfile.TemporaryDirectory(dir=destination) as scratch:
            staged = Path(scratch) / "reference"
            with reference.open("rb") as source, staged.open("xb") as output:
                shutil.copyfileobj(source, output)
            staged.rename(destination / "reference")
            if snapshot is not None:
                write_new(destination / "predictions.frozen.json", snapshot)
    except OSError:
        if not any(destination.iterdir()):
            destination.rmdir()
        raise


def sign_in_and_predict(args):
    plan, _ = design(args.root)
    directory = run_directory(args.root, args.run)
    need(plan.get("transport") == CHATGPT, "Freeze chatgpt_subscription as this benchmark's transport first")
    spec = plan["runs"][args.run]
    need(spec["arm"] in ("agent_only", "full") and not directory.exists(),
         "ChatGPT sign-in needs a fresh Agent-Only or Full run")
    if spec["arm"] == "full":
        baseline = read_seal(args.root, spec["paired_plain"])
        need(baseline["status"] == "complete", "The paired Plain result must be sealed first")
    sdk = args.chatgpt_devkit / "packages" / "local" / "dist" / "oauth.js"
    need(sdk.is_file(), "Build the official Sign in with ChatGPT DevKit before running inference")
    launcher = Path(__file__).resolve()
    registration = args.chatgpt_registration or (
        Path.home() / ".local/state/openmhs/pathology/chatgpt-registration.json"
    )
    registration = registration.resolve()
    need(not any(registration.is_relative_to(directory)
                 for directory in (TOOLS_DIR.parent, args.root.resolve(), args.inputs.resolve())),
         "Keep the ChatGPT registration outside the repository and benchmark directories")
    # Only the trusted Python coordinator receives the OAuth token from Node.
    node = str(args.chatgpt_node.resolve()) if args.chatgpt_node else "node"
    command = [node, str(launcher.with_name("chatgpt_connect.mjs")),
               str(args.chatgpt_devkit), str(registration), "--",
               sys.executable, str(launcher), "predict", "--root", str(args.root),
               "--run", args.run, "--inputs", str(args.inputs)]
    environment = os.environ.copy()
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY", CHATGPT_TOKEN, "NODE_DEBUG", "NODE_DEBUG_NATIVE"):
        environment.pop(name, None)
    return subprocess.run(command, env=environment, check=False).returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "predict", "seal-plain", "fail", "release-reference"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=Path, required=True)
        if name in ("predict", "seal-plain", "fail"):
            command.add_argument("--run", required=True)
        if name == "init":
            command.add_argument("--plan", type=Path, required=True)
        elif name == "predict":
            command.add_argument("--inputs", type=Path, required=True)
            command.add_argument("--codex-executable", type=Path,
                                 help="Run the frozen manual Agent-Only packet using signed-in Codex.")
            command.add_argument("--chatgpt-devkit", type=Path,
                                 help="Start the official browser sign-in on this computer.")
            command.add_argument("--chatgpt-node", type=Path,
                                 help="Use a specific Node.js 22.12 or newer executable.")
            command.add_argument("--chatgpt-registration", type=Path,
                                 help="Reuse an existing OpenMHS Sign in with ChatGPT registration.")
        elif name == "seal-plain":
            for argument in ("--method-run", "--prediction-ref", "--worker-ref"):
                command.add_argument(argument, type=Path, required=True)
            command.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
        elif name == "fail":
            command.add_argument("--reason", required=True)
        else:
            command.add_argument("--reference", type=Path, required=True)
            command.add_argument("--destination", type=Path, required=True)
            command.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
            command.add_argument("--verify-sealed-study", action="store_true",
                                 help="Audit a completed sealed study and save the verified seal hashes.")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            init(args.root, read(args.plan))
        elif args.command == "predict":
            if args.codex_executable:
                from pathology_benchmark.packet import predict as predict_packet

                need(not (args.chatgpt_devkit or args.chatgpt_registration or args.chatgpt_node),
                     "The manual packet runner uses the signed-in Codex executable")
                predict_packet(args.root, args.run, args.inputs, args.codex_executable)
                return 0
            if args.chatgpt_devkit:
                return sign_in_and_predict(args)
            need(args.chatgpt_registration is None and args.chatgpt_node is None,
                 "--chatgpt-registration and --chatgpt-node require --chatgpt-devkit")
            predict(args.root, args.run, args.inputs)
        elif args.command == "seal-plain":
            seal_plain(args.root, args.run, args.method_run, read(args.prediction_ref), read(args.worker_ref),
                       args.registry)
        elif args.command == "fail":
            fail(args.root, args.run, args.reason)
        else:
            release_reference(args.root, args.reference, args.destination, args.registry,
                              verify_sealed_study=args.verify_sealed_study)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
