"""Run fresh virtual-slide benchmark sessions with an input-only model interface."""
from __future__ import annotations

import argparse
from base64 import b64encode
import hashlib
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
sys.path.insert(0, str(TOOLS_DIR / "scripts"))
sys.path.insert(0, str(TOOLS_DIR.parent))
if not __package__:
    sys.path.insert(0, str(TOOLS_DIR))

from pathology_method_gate import (DEFAULT_REGISTRY, METHOD_ROUTE, digest, filehash, need, read,
                                   receipt, require_method_route, require_task_intake, text,
                                   verify_result, write_new)
from pathology_worker_receipt import CURRENT_REVISION
from pathology_benchmark.packet import CODEX_PACKET, packet_for

DESIGN = "benchmark.frozen.json"
SEAL = "sealed.json"
MODEL_ONLY_ARMS = ("model_only", "plain")
ARMS = ("agent_only", *MODEL_ONLY_ARMS, "full")
API_KEY = "api_key"
CHATGPT = "chatgpt_subscription"
CHATGPT_TOKEN = "OPENMHS_CHATGPT_ACCESS_TOKEN"
VIEW_NAMESPACE = "benchmark_views"


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value) is not None


def ref(root, path):
    return {"path": path.relative_to(root).as_posix(), "sha256": filehash(path)}


def paired_run_id(spec):
    return spec.get("paired_model_only", spec.get("paired_plain"))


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
            need("paired_model_only" not in spec or "paired_plain" not in spec,
                 "Declare the paired Model-Only run once")
            baseline = paired_run_id(spec)
            need(identifier(baseline) and isinstance(runs.get(baseline), dict)
                 and runs[baseline].get("arm") in MODEL_ONLY_ARMS,
                 "Full Harness needs its own declared Model-Only baseline")
            paired.append(baseline)
    need(len(paired) == len(set(paired)), "Use a distinct Model-Only baseline for each Full Harness run")
    legacy_packet = "agent_only_packet" in plan
    transport = plan.get("transport", API_KEY)
    need(transport in (API_KEY, CHATGPT, CODEX_PACKET), "Unknown benchmark model transport")
    if legacy_packet or transport == CODEX_PACKET:
        from pathology_benchmark.packet import validate_packet

    if legacy_packet:
        need(any(spec["arm"] == "agent_only" for spec in runs.values()), "Manual packets need an Agent-Only run")
        validate_packet(plan["agent_only_packet"])
    if transport == CODEX_PACKET:
        config = plan.get("codex_packet")
        validate_packet(config, manual=isinstance(config, dict) and "images" in config)
        need("max_output_tokens" not in plan, "Codex packet usage does not support max_output_tokens")
    else:
        need("codex_packet" not in plan, "Freeze transport: codex_packet for the signed-in Codex runner")
    prediction_arms = [spec["arm"] for spec in runs.values() if spec["arm"] not in MODEL_ONLY_ARMS]
    managed = any(packet_for(plan, arm) is None or "images" not in packet_for(plan, arm) for arm in prediction_arms)
    if managed:
        views = plan.get("views")
        initial = plan.get("initial_views")
        need(isinstance(views, dict) and all(identifier(key) and isinstance(value, dict)
                                            for key, value in views.items()), "Invalid retained-view allowlist")
        need(isinstance(initial, list) and initial and all(identifier(key) and key in views for key in initial)
             and len(set(initial)) == len(initial), "Declare the starting views")
        budget = plan.get("additional_view_budget")
        need(type(budget) is int and 0 <= budget <= len(views) - len(initial), "Invalid frozen navigation budget")
    from pathology_isolation import artifact_match
    if isinstance(plan.get("views"), dict):
        need(all(artifact_match(Path(str(key))) is None
                 and (not isinstance(value, dict) or not isinstance(value.get("path"), str)
                      or artifact_match(Path(value["path"])) is None)
                 for key, value in plan["views"].items()),
             "Prior artifacts cannot be benchmark inputs")
    hosted = any(packet_for(plan, arm) is None for arm in prediction_arms)
    if hosted and transport == CHATGPT:
        need("max_output_tokens" not in plan, "ChatGPT plan usage does not support max_output_tokens")
    elif hosted:
        need(type(plan.get("max_output_tokens")) is int and plan["max_output_tokens"] > 0,
             "Declare the per-response token budget")
    need(plan.get("reasoning_effort") in (None, "minimal", "low", "medium", "high", "xhigh"),
         "Invalid reasoning effort")
    frozen = {"plan": plan, "sha256": digest(plan), "launcher_sha256": filehash(__file__)}
    if legacy_packet or transport == CODEX_PACKET:
        frozen["packet_launcher_sha256"] = filehash(Path(__file__).with_name("packet.py"))
    root.mkdir(mode=0o700, exist_ok=False)
    write_new(root / DESIGN, frozen)


def design(root):
    frozen = read(root / DESIGN)
    need(isinstance(frozen, dict) and isinstance(frozen.get("plan"), dict)
         and text(frozen.get("launcher_sha256")),
         "Frozen benchmark design is missing its launcher binding")
    need(digest(frozen["plan"]) == frozen.get("sha256"), "Frozen benchmark changed")
    need(frozen["launcher_sha256"] == filehash(__file__), "Benchmark launcher changed after freeze")
    if "agent_only_packet" in frozen["plan"] or frozen["plan"].get("transport") == CODEX_PACKET:
        need(frozen["packet_launcher_sha256"] == filehash(Path(__file__).with_name("packet.py")),
             "Codex packet launcher changed after freeze")
    return frozen["plan"], frozen["sha256"]


def run_directory(root, run):
    plan, _ = design(root)
    need(identifier(run) and run in plan["runs"], "Unknown benchmark run")
    return root / run


_REUSE_KEYS = (
    "reused_from", "reuse_note", "reused", "copy_from", "copied_from", "inherited_from",
    "previous_run", "source_run", "prior_run", "recycled_from",
)


def reject_reuse(value):
    """Reject any attempt to relabel an older run output as a fresh session."""
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).casefold())
            need(
                normalized not in {re.sub(r"[^a-z0-9]", "", name) for name in _REUSE_KEYS}
                and "reuse" not in normalized and "recycl" not in normalized
                and "copiedfrom" not in normalized and "inheritedfrom" not in normalized,
                "Benchmark outputs cannot be reused from another run",
            )
            reject_reuse(item)
    elif isinstance(value, list):
        for item in value:
            reject_reuse(item)
    return value


def require_benchmark_route(method_run, method):
    """Bind a benchmark method run to a current route with verified user approvals."""
    need(
        method.get("harness_revision") == CURRENT_REVISION,
        "Freeze the method with the current harness",
    )
    need(isinstance(method.get("method_route"), dict), "Benchmark method run needs its verified method route")
    require_method_route(Path(method_run), method, new_plan=True)
    return method["method_route"]


def read_seal(root, run):
    directory = run_directory(root, run)
    value = read(directory / SEAL)
    need(isinstance(value, dict), "Prediction seal must be an object")
    reject_reuse(value)
    plan, sha = design(root)
    need(value.get("design_sha256") == sha and value.get("run") == run
         and value.get("arm") == plan["runs"][run]["arm"],
         "Prediction seal belongs to a different benchmark run")
    need(value.get("status") in ("complete", "failed"), "Prediction session remains open")
    if run in plan["runs"] and plan["runs"][run]["arm"] in MODEL_ONLY_ARMS and value["status"] == "complete":
        need(text(value.get("method_run")) and isinstance(value.get("worker_result"), dict),
             "Model-Only prediction seal must bind its verified method run")
        need(value["worker_result"].get("status") == "INFERENCE_BOUND",
             "Model-Only prediction seal lacks verified worker evidence")
    if value["status"] == "complete":
        receipt(directory, value.get("prediction"))
    return value


def seal(root, run, status, **fields):
    plan, sha = design(root)
    directory = run_directory(root, run)
    value = {"run": run, "arm": plan["runs"][run]["arm"],
             "design_sha256": sha, "status": status, **fields}
    reject_reuse(value)
    write_new(directory / SEAL, value)


def seal_plain(root, run, method_run, prediction, worker, registry):
    """Accept a JSON prediction generated by this run's isolated worker."""
    plan, sha = design(root)
    directory = run_directory(root, run)
    need(plan["runs"][run]["arm"] in MODEL_ONLY_ARMS, "This run is not a Model-Only run")
    frozen = read(method_run / "method_plan.frozen.json")
    method = frozen["plan"]
    need(method.get("harness_revision") == CURRENT_REVISION,
         "Freeze the method with the current harness")
    need(method.get("benchmark_session") == {"design_sha256": sha, "run": run}
         and method["source_digest"] == plan["source_digest"] and method["query"] == plan["query"],
         "Model-Only inference must be frozen for this benchmark run and query")
    require_benchmark_route(method_run, method)
    proof = verify_result(method_run, prediction, worker, registry)
    routed = require_task_intake(method, method_run)
    if routed["region_proposal_required"]:
        from pathology_region_proposal import verify

        proof["plain_region_sha256"] = verify(method_run, frozen, registry, "model_only")["plain_sha256"]
    value = read(receipt(method_run, prediction))
    directory.mkdir(mode=0o700)
    write_new(directory / "prediction.json", value)
    seal(root, run, "complete", prediction=ref(directory, directory / "prediction.json"),
         worker_result=proof, method_run=str(method_run.resolve()))


def paired_plain(root, plan, run):
    paired = paired_run_id(plan["runs"][run])
    baseline = read_seal(root, paired)
    need(baseline["status"] == "complete" and baseline.get("worker_result", {}).get("status") == "INFERENCE_BOUND"
         and text(baseline.get("method_run")), "The paired Model-Only result must be verified and sealed first")
    directory = run_directory(root, paired)
    path = receipt(directory, baseline["prediction"])
    prediction = path.read_bytes()
    need(hashlib.sha256(prediction).hexdigest() == baseline["prediction"]["sha256"],
         "Paired Model-Only prediction changed while preparing review")
    need(isinstance(json.loads(prediction), dict), "The paired Model-Only prediction must be a JSON object")
    seal_bytes = (directory / SEAL).read_bytes()
    need(json.loads(seal_bytes) == baseline, "Paired Model-Only seal changed while preparing review")
    return baseline, prediction.decode(), hashlib.sha256(seal_bytes).hexdigest()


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
    need(spec["arm"] in ("agent_only", "full"), "Model-Only predictions must come from an isolated worker")
    need(packet_for(plan, spec["arm"]) is None,
         "This benchmark must use predict --codex-executable for its Codex packet")
    transport = plan.get("transport", API_KEY)
    if send is None:
        credential(transport)

        def send(payload):
            return request_model(payload, transport)

    inputs = [{"role": "developer", "content": "Return the prediction as JSON. " + plan["output_format"]},
              {"role": "user", "content": plan["query"]}]
    if spec["arm"] == "full":
        _, prediction, _ = paired_plain(root, plan, run)
        inputs.append({"role": "user", "content": "Frozen Model-Only prediction for this pair:\n" + prediction})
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
                     response_ids=call_ids, views=reads, transport=transport)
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
        seal(root, run, "failed", failure=type(exc).__name__, response_ids=call_ids, views=reads,
             transport=transport)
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
        baseline = seals[paired_run_id(spec)]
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
             "Full Harness used a different Model-Only baseline")


def _verify_seal_session(plan, run, entry):
    arm = plan["runs"][run]["arm"]
    if arm in MODEL_ONLY_ARMS:
        return
    expected_transport = plan.get("transport", API_KEY)
    pocket = packet_for(plan, arm)
    manual = pocket is not None and "images" in pocket
    if manual:
        initial = pocket["initial_views"]
        allowed_views = pocket["images"].keys()
        budget = pocket["additional_view_budget"]
    else:
        initial = plan["initial_views"]
        allowed_views = plan["views"].keys()
        budget = plan["additional_view_budget"]
    response_ids = entry.get("response_ids")
    need(isinstance(response_ids, list) and response_ids
         and all(text(item) for item in response_ids) and len(response_ids) == len(set(response_ids)),
         "Prediction session lacks unique completed response IDs")
    views = entry.get("views")
    need(isinstance(views, list) and views[:len(initial)] == initial
         and len(views) == len(set(views)) and set(views) <= allowed_views
         and len(views) - len(initial) <= budget
         and len(response_ids) == len(views) - len(initial) + 1,
         "Invalid sealed view sequence")
    if expected_transport == CHATGPT:
        need(entry.get("transport") == CHATGPT, "Prediction was not sealed by the ChatGPT session")
    elif expected_transport == CODEX_PACKET:
        need(entry.get("transport") == CODEX_PACKET, "Prediction was not sealed by the Codex packet runner")
    elif entry.get("transport") is not None:
        need(entry.get("transport") == expected_transport,
             "Prediction session transport differs from the frozen design")


def _method_for(study, run, method_run):
    plan = study["plan"]
    need(run in plan["runs"], "Unknown run")
    frozen = read(method_run / "method_plan.frozen.json")
    method = frozen.get("plan")
    need(isinstance(method, dict), "Method plan must be an object")
    need(method.get("benchmark_session") == {"design_sha256": study["sha256"], "run": run},
         "Method is not bound to this replicate")
    need(method.get("query") == plan.get("query") and method.get("source_digest") == plan.get("source_digest"),
         "Method plan belongs to a different benchmark query or source")
    require_benchmark_route(method_run, method)
    return method


def _verify_model_only_seal(root, plan, sha, run, entry, registry):
    need(text(entry.get("method_run")), "Model-Only prediction seal lacks its method run")
    method_run = Path(entry["method_run"]).resolve()
    method = _method_for({"plan": plan, "sha256": sha}, run, method_run)
    proof = entry.get("worker_result")
    need(isinstance(proof, dict) and proof.get("status") == "INFERENCE_BOUND",
         "Model-Only prediction lacks verified worker evidence")
    need(entry.get("arm") == plan["runs"][run]["arm"], "Model-Only seal arm mismatch")
    frozen = read(method_run / "method_plan.frozen.json")
    plan_sha = frozen.get("plan_sha256")
    need(text(plan_sha) and proof.get("plan_sha256") == plan_sha,
         "Model-Only worker evidence belongs to a different frozen method plan")
    need(isinstance(proof.get("result_sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", proof["result_sha256"]),
         "Model-Only worker evidence lacks its verified result hash")
    return {
        "method_run": str(method_run),
        "method_route_sha256": method["method_route"]["sha256"],
        "plan_sha256": plan_sha,
        "result_sha256": proof["result_sha256"],
    }


def verify_study_snapshot(root, plan, sha, registry):
    """Build the audit record for an explicitly requested sealed study."""
    seals = {run: read_seal(root, run) for run in plan["runs"]}
    completed = [entry for entry in seals.values() if entry["status"] == "complete"]
    need(completed, "A sealed-study audit needs at least one completed prediction")
    response_ids = [response for entry in seals.values() for response in entry.get("response_ids", [])]
    need(len(response_ids) == len(set(response_ids)), "Prediction sessions reused a model response")
    method_runs = []
    bindings = {}
    for run, entry in seals.items():
        if entry["status"] != "complete":
            continue
        spec = plan["runs"][run]
        _verify_seal_session(plan, run, entry)
        if spec["arm"] in MODEL_ONLY_ARMS:
            method_run = str(Path(entry["method_run"]).resolve())
            need(method_run not in method_runs, "Benchmark replicated a method run across runs")
            method_runs.append(method_run)
            bindings[run] = _verify_model_only_seal(root, plan, sha, run, entry, registry)
        if spec["arm"] == "full":
            paired = paired_run_id(spec)
            need(paired in seals, "Full Harness run lacks its paired Model-Only replicate")
            baseline = seals[paired]
            need(entry.get("paired_plain") == paired and baseline["status"] == "complete"
                 and entry.get("paired_plain_sha256") == baseline["prediction"]["sha256"]
                 and entry.get("paired_plain_seal_sha256") == filehash(root / paired / SEAL),
                 "Full Harness review does not bind its verified paired Model-Only prediction")
        packet = packet_for(plan, spec["arm"])
        if packet is None:
            continue
        need(entry.get("transport") == CODEX_PACKET, "Prediction was not sealed by the Codex packet runner")
    verify_full_regions(plan, seals, registry)
    return {
        "design_sha256": sha,
        "runs": {run: filehash(root / run / SEAL) for run in seals},
        "method_runs": bindings,
    }


def release_reference(root, reference, destination, registry=DEFAULT_REGISTRY, *, verify_sealed_study=False):
    """Copy the reference for scoring independently of prediction status."""
    plan, sha = design(root)
    configs = [packet_for(plan, arm) for arm in ("agent_only", "full")
               if any(spec["arm"] == arm for spec in plan["runs"].values())]
    if any(config is not None for config in configs):
        from pathology_benchmark.packet import protected_paths

        need(all(any(reference.resolve().is_relative_to(path) for path in protected_paths(config))
                 for config in configs if config is not None),
             "Reference location was not protected by the packet design")
        if plan.get("transport") == CODEX_PACKET:
            for run, spec in plan["runs"].items():
                config = packet_for(plan, spec["arm"])
                if config is not None and not (root / run / SEAL).is_file():
                    need(any(destination.resolve().is_relative_to(path) for path in protected_paths(config)),
                         "Keep the evaluation destination protected while Codex packet runs remain open")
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
         "ChatGPT sign-in needs a fresh Agent-Only or Full Harness run")
    need(packet_for(plan, spec["arm"]) is None, "Use the signed-in Codex packet runner for this run")
    if spec["arm"] == "full":
        paired_plain(args.root, plan, args.run)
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
    for name in ("init", "predict", "seal-model-only", "fail", "release-reference"):
        aliases = ["seal-plain"] if name == "seal-model-only" else []
        command = commands.add_parser(name, aliases=aliases)
        command.add_argument("--root", type=Path, required=True)
        if name in ("predict", "seal-model-only", "fail"):
            command.add_argument("--run", required=True)
        if name == "init":
            command.add_argument("--plan", type=Path, required=True)
        elif name == "predict":
            command.add_argument("--inputs", type=Path, required=True)
            command.add_argument("--codex-executable", type=Path,
                                 help="Run a frozen Agent-Only (AO) or Full Harness (FH) packet using signed-in Codex.")
            command.add_argument("--chatgpt-devkit", type=Path,
                                 help="Start the official browser sign-in on this computer.")
            command.add_argument("--chatgpt-node", type=Path,
                                 help="Use a specific Node.js 22.12 or newer executable.")
            command.add_argument("--chatgpt-registration", type=Path,
                                 help="Reuse an existing OpenMHS Sign in with ChatGPT registration.")
        elif name == "seal-model-only":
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
            plan, _ = design(args.root)
            run_directory(args.root, args.run)
            if args.codex_executable or packet_for(plan, plan["runs"][args.run]["arm"]) is not None:
                from pathology_benchmark.packet import predict as predict_packet

                need(not (args.chatgpt_devkit or args.chatgpt_registration or args.chatgpt_node),
                     "The packet runner uses the signed-in Codex executable")
                executable = args.codex_executable or shutil.which("codex")
                need(executable, "Install Codex or supply --codex-executable")
                predict_packet(args.root, args.run, args.inputs, Path(executable))
                return 0
            if args.chatgpt_devkit:
                return sign_in_and_predict(args)
            need(args.chatgpt_registration is None and args.chatgpt_node is None,
                 "--chatgpt-registration and --chatgpt-node require --chatgpt-devkit")
            predict(args.root, args.run, args.inputs)
        elif args.command in ("seal-model-only", "seal-plain"):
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
