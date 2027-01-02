"""Record and validate independent model selection, checkpoint review and adaptation decisions."""

import fcntl
import json
import os
from pathlib import Path

from pathology_setup import SHA256_RE, task_intake

from pathology_evidence import digest, need, now, number, read, receipt, text
from pathology_approvals import (
    APPROVAL_STAGES,
    bind_user_approval,
    pending_request,
    validate_user_approval,
)


from pathology_catalog_review import validate_data_catalog_review
from pathology_checkpoints import (
    accept_limitations,
    catalog_selection,
    checkpoint_coverage,
    checkpoint_limitations,
    checkpoint_usable,
    endpoint_limitations,
    proposal_limitations,
    route_fields,
    usable_endpoint,
    validate_adaptation_proposal,
    validate_current_checkpoint,
    validate_current_proposal,
)

METHOD_ROUTE = "method_route.jsonl"
ROUTE_VERSION = 7
STRUCTURED_ROUTE_VERSIONS = (2, 3, 4, 5, 6, 7)
LEGACY_ROUTE_VERSIONS = tuple(version for version in STRUCTURED_ROUTE_VERSIONS if version < ROUTE_VERSION)
WORKFLOW_RELEASE_ENV = "MICROWORLD_WORKFLOW_RELEASE"

REQUEST_SCOPE = {
    "task_request_defines": "scope_only",
    "method_family_authorized": False,
    "checkpoint_authorized": False,
    "adaptation_route_authorized": False,
    "execution_authorized": False,
}
GATE_POLICY = "all_gates_required"
PRIOR_ARTIFACT_KINDS = ("checkpoint", "run", "report", "prediction", "other")
PRIOR_ARTIFACT_FIELDS = ("kind", "location", "description", "provenance", "intended_use")


def validate_prior_artifact_item(item, label="Prior artifact"):
    need(isinstance(item, dict), f"{label} must be an object")
    route_fields(item, PRIOR_ARTIFACT_FIELDS)
    need(item.get("kind") in PRIOR_ARTIFACT_KINDS, f"{label} kind must be one of: {', '.join(PRIOR_ARTIFACT_KINDS)}")


def validate_prior_artifacts(record):
    need(isinstance(record, dict), "Selection must declare prior_artifacts as an object")
    need(type(record.get("found")) is bool, "Selection prior_artifacts.found must be Boolean")
    items = record.get("items")
    need(isinstance(items, list), "Selection prior_artifacts.items must be a list")
    need(record["found"] == bool(items), "Selection prior_artifacts.found must match its reported items")
    for item in items:
        validate_prior_artifact_item(item, "Reported prior artifact")


def route_version(events):
    return events.get("selection", {}).get("route_version")


def current_route(events):
    return route_version(events) in STRUCTURED_ROUTE_VERSIONS


def latest_route(events):
    return route_version(events) == ROUTE_VERSION


def route_status_v2(events):
    if "selection" not in events:
        return "METHOD_SELECTION_REQUIRED"
    selection_decision = events.get("selection_decision")
    if selection_decision is None:
        return "WAITING_SELECTION_APPROVAL"
    if selection_decision["decision"] == "stop":
        return "ROUTE_STOPPED"
    if "discovery" not in events:
        return "CHECKPOINT_DISCOVERY_READY"
    if "checkpoint" not in events:
        return "CHECKPOINT_DISCOVERY_STARTED"
    checkpoint = events["checkpoint"]
    if checkpoint["status"] in ("compatible", "not_required"):
        decision = events.get("checkpoint_decision")
        if decision is None:
            return "WAITING_CHECKPOINT_DECISION"
        if decision["decision"] == "use_existing":
            return "CHECKPOINT_RESOLVED"
        if decision["decision"] == "stop":
            return "ROUTE_STOPPED"
    if "proposal" not in events:
        return "ADAPTATION_RESEARCH_REQUIRED"
    if "adaptation_decision" in events:
        decision = events["adaptation_decision"]["decision"]
        return {
            "use_existing": "CHECKPOINT_RESOLVED",
            "stop": "ROUTE_STOPPED",
            "keep_searching": "ADAPTATION_SEARCH_CONTINUES",
        }[decision]
    if "approval" not in events:
        return "WAITING_ADAPTATION_DECISION"
    if "adapted_checkpoint" not in events:
        return "ADAPTATION_AUTHORIZED"
    if "adapted_decision" not in events:
        return "WAITING_ADAPTED_CHECKPOINT_DECISION"
    return (
        "ADAPTED_CHECKPOINT_RESOLVED"
        if events["adapted_decision"]["decision"] == "use_adapted"
        else "ROUTE_STOPPED"
    )


def route_status_v3(events):
    if "selection" not in events:
        return "METHOD_SELECTION_REQUIRED"
    selection_decision = events.get("selection_decision")
    if selection_decision is None:
        return "WAITING_SELECTION_APPROVAL"
    if selection_decision["decision"] == "stop":
        return "ROUTE_STOPPED"
    if "discovery" not in events:
        return "CHECKPOINT_DISCOVERY_READY"
    if "checkpoint" not in events:
        return "CHECKPOINT_DISCOVERY_STARTED"
    # Version 3 always requires a proposal before any final checkpoint decision.
    if "proposal" not in events:
        return "ADAPTATION_RESEARCH_REQUIRED"
    if "adaptation_decision" in events:
        decision = events["adaptation_decision"]["decision"]
        return {
            "use_existing": "CHECKPOINT_RESOLVED",
            "stop": "ROUTE_STOPPED",
            "keep_searching": "ADAPTATION_SEARCH_CONTINUES",
        }[decision]
    if "approval" not in events:
        return "WAITING_ADAPTATION_DECISION"
    if "adapted_checkpoint" not in events:
        return "ADAPTATION_AUTHORIZED"
    if "adapted_decision" not in events:
        return "WAITING_ADAPTED_CHECKPOINT_DECISION"
    return (
        "ADAPTED_CHECKPOINT_RESOLVED"
        if events["adapted_decision"]["decision"] == "use_adapted"
        else "ROUTE_STOPPED"
    )


def route_status_v4(events):
    if "selection" not in events:
        return "METHOD_SELECTION_REQUIRED"
    selection_decision = events.get("selection_decision")
    if selection_decision is None:
        return "WAITING_SELECTION_APPROVAL"
    if selection_decision["decision"] == "stop":
        return "ROUTE_STOPPED"
    if "discovery" not in events:
        return "CHECKPOINT_DISCOVERY_READY"
    if "checkpoint" not in events:
        return "CHECKPOINT_DISCOVERY_STARTED"
    if "proposal" not in events:
        return "ADAPTATION_RESEARCH_REQUIRED"
    if "adaptation_decision" in events:
        decision = events["adaptation_decision"]["decision"]
        return {
            "use_existing": "CHECKPOINT_RESOLVED",
            "decline_adaptation_and_use_existing": "CHECKPOINT_RESOLVED",
            "stop": "ROUTE_STOPPED",
            "keep_searching": "ADAPTATION_SEARCH_CONTINUES",
        }[decision]
    if "approval" not in events:
        return "WAITING_ADAPTATION_DECISION"
    if "adapted_checkpoint" not in events:
        return "ADAPTATION_AUTHORIZED"
    if "adapted_decision" not in events:
        return "WAITING_ADAPTED_CHECKPOINT_DECISION"
    return (
        "ADAPTED_CHECKPOINT_RESOLVED"
        if events["adapted_decision"]["decision"] == "use_adapted"
        else "ROUTE_STOPPED"
    )


def route_status_legacy(events):
    if "selection" not in events:
        return "METHOD_SELECTION_REQUIRED"
    if "discovery" not in events:
        return "CHECKPOINT_DISCOVERY_READY"
    if "checkpoint" not in events:
        return "CHECKPOINT_DISCOVERY_STARTED"
    checkpoint = events["checkpoint"]
    if checkpoint["status"] in ("compatible", "not_required"):
        return "CHECKPOINT_RESOLVED"
    if "proposal" not in events:
        return "ADAPTATION_RESEARCH_REQUIRED"
    if events["proposal"].get("outcome") == "blocked":
        return "ADAPTATION_BLOCKED"
    if "approval" not in events:
        return "WAITING_USER"
    return "ADAPTATION_AUTHORIZED"


def prior_artifact_pending(events):
    """A reported artifact or selection declaration needs a fresh user decision."""
    if "selection_decision" not in events:
        return False
    if events["selection_decision"].get("decision") != "approve":
        return False
    if "prior_artifact_decision" in events:
        return False
    if "prior_artifact" in events:
        return True
    items = ((events.get("selection") or {}).get("prior_artifacts") or {}).get("items") or []
    return bool(items)


def pending_prior_artifacts(events):
    if "prior_artifact" in events:
        return [events["prior_artifact"]]
    return list(((events.get("selection") or {}).get("prior_artifacts") or {}).get("items") or [])


def route_status_v7(events):
    if "selection" not in events:
        return "METHOD_SELECTION_REQUIRED"
    selection_decision = events.get("selection_decision")
    if selection_decision is None:
        return "WAITING_SELECTION_APPROVAL"
    if selection_decision["decision"] == "stop":
        return "ROUTE_STOPPED"
    if (
        "prior_artifact_decision" in events
        and events["prior_artifact_decision"].get("decision") == "stop"
    ):
        return "ROUTE_STOPPED"
    if prior_artifact_pending(events):
        return "WAITING_PRIOR_ARTIFACT_DECISION"
    return route_status_v4(events)


def route_status(events):
    version = route_version(events)
    if version == 2:
        return route_status_v2(events)
    if version == 3:
        return route_status_v3(events)
    if version in (4, 5, 6):
        return route_status_v4(events)
    if version == 7:
        return route_status_v7(events)
    return route_status_legacy(events)


def expected_route_stage(events):
    base = {
        "METHOD_SELECTION_REQUIRED": "selection",
        "CHECKPOINT_DISCOVERY_READY": "discovery",
        "CHECKPOINT_DISCOVERY_STARTED": "checkpoint",
        "ADAPTATION_RESEARCH_REQUIRED": "proposal",
        "WAITING_USER": "approval",
    }
    version = route_version(events)
    if version in (3, 4, 5, 6, 7):
        stages = {
            **base,
            "WAITING_SELECTION_APPROVAL": "selection_decision",
            "WAITING_PRIOR_ARTIFACT_DECISION": "prior_artifact_decision",
            "WAITING_ADAPTATION_DECISION": ("approval", "adaptation_decision"),
            "ADAPTATION_SEARCH_CONTINUES": "proposal",
            "ADAPTATION_AUTHORIZED": ("training_execution", "adapted_checkpoint"),
            "WAITING_ADAPTED_CHECKPOINT_DECISION": "adapted_decision",
        }
        expected = stages.get(route_status(events))
        if version == 7 and expected is not None and route_status(events) not in (
            "METHOD_SELECTION_REQUIRED",
            "WAITING_PRIOR_ARTIFACT_DECISION",
            "ROUTE_STOPPED",
        ):
            return expected + ("prior_artifact",) if isinstance(expected, tuple) else (expected, "prior_artifact")
        return expected
    if version == 2:
        return {
            **base,
            "WAITING_SELECTION_APPROVAL": "selection_decision",
            "WAITING_CHECKPOINT_DECISION": "checkpoint_decision",
            "WAITING_ADAPTATION_DECISION": ("approval", "adaptation_decision"),
            "ADAPTATION_SEARCH_CONTINUES": "proposal",
            "ADAPTATION_AUTHORIZED": ("training_execution", "adapted_checkpoint"),
            "WAITING_ADAPTED_CHECKPOINT_DECISION": "adapted_decision",
        }.get(route_status(events))
    return base.get(route_status(events))


def _require_decision_authorization(record, version, stage):
    if version is not None and version >= 6:
        need(
            "user_authorization" not in record,
            "Current routes do not accept free-text user_authorization; only verified user_approval is valid",
        )
        need(
            isinstance(record.get("user_approval"), dict),
            "Route decision requires verified user_approval evidence",
        )
        return
    route_fields(record, ("user_authorization",))


def validate_route_event(root, events, stage, record, route_head=None, used_turn_ids=None):
    version = route_version(events)
    expected = expected_route_stage(events)
    allowed = expected if isinstance(expected, tuple) else (expected,)
    need(stage in allowed, f"Cannot record {stage} while method route is {route_status(events)}")
    need(isinstance(record, dict), f"Method route {stage} must be an object")
    if stage == "selection":
        request = read(receipt(root, record.get("task_intake")))
        task_intake(request, legacy="catalog_models" not in record)
        route_fields(record, ("model", "method_id", "method", "scope", "domain", "preprocessing"))
        if "catalog_models" in record:
            need(
                record["catalog_models"] == list(catalog_selection(record["model"])),
                "Model selection differs from the catalog families",
            )
        need(
            record.get("independent") is True,
            "Attest that selection used independent evidence before inspecting checkpoint inventory or prior runs",
        )
        evidence = record.get("evidence")
        need(isinstance(evidence, list) and evidence, "Cite independent model or dataset evidence")
        for item in evidence:
            need(isinstance(item, dict), "Independent evidence needs a source and finding")
            route_fields(item, ("source", "finding"))
        endpoints = record.get("endpoints")
        need(
            isinstance(endpoints, dict)
            and endpoints
            and all(text(key) and text(value) for key, value in endpoints.items()),
            "Declare each endpoint ID and its required label or boundary definition",
        )
        for field in ("model_mpp", "physical_context_um"):
            pair = record.get(field)
            need(
                isinstance(pair, list) and len(pair) == 2 and all(number(v) and v > 0 for v in pair),
                f"Method route {field} needs a positive X/Y pair",
            )
        if record.get("route_version") in (3, 4, 5, 6, ROUTE_VERSION):
            route_fields(
                record, ("target_organ", "target_stain", "starting_weights", "task_head", "adaptation_route")
            )
            labels = record.get("target_labels")
            need(
                isinstance(labels, dict)
                and labels.keys() == endpoints.keys()
                and all(text(label) for label in labels.values())
                and len(set(labels.values())) == len(labels),
                "Declare a distinct target label for every endpoint, including each requested phenotype or structure",
            )
            required = request.get("required_labels")
            need(
                isinstance(required, list)
                and all(text(label) for label in required)
                and len(required) == len(set(required))
                and set(required) == set(labels.values()),
                "The selection must cover every individual required_label in the task intake",
            )
            for key in ("organ", "stain"):
                value = request.get(key)
                if text(value):
                    need(
                        record["target_" + key].strip().casefold() == value.strip().casefold(),
                        f"Selected target {key} differs from the task intake",
                    )
            if record.get("route_version") in (5, 6, ROUTE_VERSION):
                validate_data_catalog_review(record, request)
        if record.get("route_version") == ROUTE_VERSION:
            need(
                isinstance(record.get("workflow_release"), str)
                and SHA256_RE.fullmatch(record["workflow_release"]),
                "Current method routes require a verified workflow_release SHA-256",
            )
            need(
                record.get("request_scope") == REQUEST_SCOPE,
                "Selection must state that the task request defines scope only and does not authorize "
                "a model family, checkpoint, adaptation route, or execution",
            )
            need(
                record.get("gate_policy") == GATE_POLICY,
                "Selection must use gate_policy: all_gates_required; no workflow shortcut may bypass the harness gates",
            )
            validate_prior_artifacts(record.get("prior_artifacts"))
        elif "workflow_release" in record:
            need(
                isinstance(record["workflow_release"], str)
                and SHA256_RE.fullmatch(record["workflow_release"]),
                "Method route workflow_release must be a verified release SHA-256",
            )
    if stage == "prior_artifact":
        need(
            version is not None and version >= 7,
            "Prior artifact reports require the current method route",
        )
        validate_prior_artifact_item(record)
    if stage == "prior_artifact_decision":
        _require_decision_authorization(record, version, stage)
        need(
            record.get("decision") in ("allow_prior_artifacts", "exclude_prior_artifacts", "stop"),
            "Choose whether to allow use of the reported prior artifact(s), exclude them, or stop",
        )
    if stage == "selection_decision":
        _require_decision_authorization(record, version, stage)
        need(record.get("decision") in ("approve", "stop"), "Approve or stop the selected method")
    if stage == "checkpoint":
        status = record.get("status")
        need(
            status in ("compatible", "unavailable", "incompatible", "not_required"),
            "Declare the checkpoint discovery outcome",
        )
        route_fields(record, ("evidence",))
        if status == "compatible":
            sha256 = record.get("sha256", "")
            need(
                isinstance(sha256, str) and SHA256_RE.fullmatch(sha256),
                "Record the verified checkpoint SHA-256",
            )
            route_fields(record, ("provenance",))
            labels = record.get("output_labels")
            need(
                isinstance(labels, dict)
                and labels.keys() == events["selection"]["endpoints"].keys()
                and all(text(value) for value in labels.values()),
                "A compatible checkpoint must map actual labels for every independently selected endpoint",
            )
        elif status != "not_required":
            route_fields(record, ("shortfall",))
        if current_route(events) and status != "not_required":
            validate_current_checkpoint(record, events["selection"])
    if stage == "checkpoint_decision":
        _require_decision_authorization(record, version, stage)
        need(
            record.get("decision") in ("use_existing", "research", "stop"),
            "Choose existing checkpoint, research or stop",
        )
        if events["checkpoint"]["status"] == "not_required":
            need(
                record["decision"] != "research",
                "A retrieval route without a checkpoint requires a new model selection for adaptation",
            )
    if stage == "proposal":
        validate_adaptation_proposal(record)
        if current_route(events):
            allowed = (
                ("viable", "blocked")
                if route_version(events) == 2
                else ("viable", "blocked", "not_needed")
            )
            need(record.get("outcome") in allowed, "Declare the adaptation research outcome")
            validate_current_proposal(record, events)
    if stage == "approval":
        _require_decision_authorization(record, version, stage)
        if current_route(events):
            need(
                events["proposal"].get("outcome") == "viable",
                "Blocked research or a no-adaptation proposal cannot authorize fitting",
            )
            accept_limitations(record, proposal_limitations(events["proposal"], events["checkpoint"]))
    if stage == "adaptation_decision":
        _require_decision_authorization(record, version, stage)
        allowed = ["use_existing", "keep_searching", "stop"]
        if route_version(events) >= 4:
            allowed.append("decline_adaptation_and_use_existing")
        need(
            record.get("decision") in allowed,
            "Choose existing checkpoint, keep searching or stop",
        )
        if record["decision"] == "decline_adaptation_and_use_existing":
            need(
                events["proposal"].get("outcome") == "viable",
                "Declining adaptation is reserved for a viable adaptation proposal",
            )
        if route_version(events) >= 4 and record["decision"] == "use_existing":
            need(
                events["proposal"].get("outcome") != "viable",
                "A viable adaptation proposal requires the explicit decline_adaptation_and_use_existing decision",
            )
        if record["decision"] in ("use_existing", "decline_adaptation_and_use_existing"):
            checkpoint = events["checkpoint"]
            if route_version(events) == 2:
                need(
                    checkpoint_usable(checkpoint),
                    "No verified usable existing checkpoint is available",
                )
                required = checkpoint_limitations(checkpoint)
            else:
                if checkpoint.get("status") != "not_required":
                    need(
                        checkpoint_usable(checkpoint),
                        "No verified usable existing checkpoint is available",
                    )
                required = sorted(
                    set(checkpoint_limitations(checkpoint))
                    | set(proposal_limitations(events["proposal"], checkpoint))
                )
            accept_limitations(record, required)
    if stage == "training_execution":
        need(
            record.get("exit_code") == 0
            and isinstance(record.get("command"), list)
            and record["command"]
            and all(text(arg) for arg in record["command"]),
            "Record a successful authorized fitting command",
        )
    if stage == "adapted_checkpoint":
        need(
            "training_execution" in events, "Run authorized adaptation before recording its fitted checkpoint"
        )
        need(
            text(record.get("sha256")) and SHA256_RE.fullmatch(record["sha256"]),
            "Record the fitted checkpoint SHA-256",
        )
        route_fields(record, ("provenance",))
        training = read(receipt(root, record.get("training_record")))
        validation = read(receipt(root, record.get("validation_record")))
        for name, evidence in (("training_record", training), ("validation_record", validation)):
            need(
                isinstance(evidence, dict) and evidence.get("checkpoint_sha256") == record["sha256"],
                f"{name} must bind the fitted checkpoint hash",
            )
        planned = events["proposal"]["endpoint_plan"]
        adapting = sorted(key for key, item in planned.items() if item["strategy"] == "adapt")
        sources = sorted(
            {
                source
                for item in planned.values()
                if item["strategy"] == "adapt"
                for source in item["datasets"]
            }
        )
        need(
            training.get("method_id") == events["proposal"]["method_id"]
            and training.get("adapted_endpoints") == adapting
            and training.get("training_sources") == sources,
            "Fitted training provenance differs from the approved endpoints or dataset sources",
        )
        findings = validation.get("endpoints")
        need(
            isinstance(findings, dict)
            and findings.keys() == planned.keys()
            and all(text(value) for value in findings.values()),
            "Record validation evidence or its limitations for each selected endpoint",
        )
        review = checkpoint_coverage(record, events["selection"])
        for endpoint, item in review.items():
            if events["proposal"]["endpoint_plan"][endpoint]["strategy"] == "unsupported":
                need(not usable_endpoint(item), f"Fitting cannot expand the approved scope to {endpoint}")
    if stage == "adapted_decision":
        _require_decision_authorization(record, version, stage)
        need(record.get("decision") in ("use_adapted", "stop"), "Accept or stop the adapted checkpoint")
        if record["decision"] == "use_adapted":
            need(
                checkpoint_usable(events["adapted_checkpoint"]),
                "No verified usable adapted checkpoint is available",
            )
            accept_limitations(record, checkpoint_limitations(events["adapted_checkpoint"]))
    if version is not None and version >= 4 and stage in APPROVAL_STAGES:
        validate_user_approval(events, stage, record, route_head=route_head, used_turn_ids=used_turn_ids)


def _used_turn_ids(stream):
    position = stream.tell()
    stream.seek(0)
    used = set()
    for line in stream:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        record = row.get("record") if isinstance(row, dict) else None
        if isinstance(record, dict) and isinstance(record.get("user_approval"), dict):
            turn = record["user_approval"].get("user_turn_id")
            if text(turn):
                used.add(turn)
    stream.seek(position)
    return used


def read_route(root, stream):
    events = {}
    previous = None
    used_turns = set()
    for line in stream:
        row = json.loads(line)
        need(isinstance(row, dict), "Invalid method route event")
        sha256 = row.pop("sha256", None)
        need(row.get("previous_sha256") == previous and digest(row) == sha256, "Method route history changed")
        stage, record = row["stage"], row["record"]
        validate_route_event(root, events, stage, record, route_head=previous, used_turn_ids=set(used_turns))
        if isinstance(record, dict) and isinstance(record.get("user_approval"), dict):
            turn = record["user_approval"].get("user_turn_id")
            if text(turn):
                used_turns.add(turn)
        if stage == "proposal" and route_status(events) == "ADAPTATION_SEARCH_CONTINUES":
            events.pop("adaptation_decision")
        if stage == "prior_artifact":
            events.pop("prior_artifact_decision", None)
        events[stage] = record
        previous = sha256
    return events, previous


def record_method_route(root, stage, record):
    root = Path(root).resolve()
    path = root / METHOD_ROUTE
    need(not path.is_symlink(), "The method route must be a run-local file")
    need(
        stage == "selection" or path.is_file(),
        "Record the independent method selection before checkpoint discovery",
    )
    if stage == "selection":
        need(isinstance(record, dict), "Method selection must be an object")
        need(text(record.get("model")), "Method route needs model")
        release = os.environ.get(WORKFLOW_RELEASE_ENV)
        need(
            isinstance(release, str) and SHA256_RE.fullmatch(release),
            "Selecting a new method requires the verified server workflow release hash",
        )
        if "workflow_release" in record:
            need(
                record["workflow_release"] == release,
                "Selection workflow_release differs from the verified server release",
            )
        record = {**record, "workflow_release": release}
        record = {
            **record,
            "route_version": ROUTE_VERSION,
            "catalog_models": list(catalog_selection(record["model"])),
        }
    with path.open("a+" if stage == "selection" else "r+", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        events, previous = read_route(root, stream)
        current_head = previous
        if stage != "discovery" or stage not in events:
            used_turns = _used_turn_ids(stream)
            expected = expected_route_stage(events)
            allowed = expected if isinstance(expected, tuple) else (expected,)
            need(stage in allowed, f"Cannot record {stage} while method route is {route_status(events)}")
            if route_version(events) is not None and route_version(events) >= 4 and stage in APPROVAL_STAGES:
                record = bind_user_approval(
                    root, events, stage, record, route_head=previous, used_turn_ids=used_turns
                )
            validate_route_event(
                root, events, stage, record, route_head=previous, used_turn_ids=used_turns
            )
            row = dict(stage=stage, record=record, previous_sha256=previous, recorded_at=now())
            row_sha = digest(row)
            stream.write(json.dumps({**row, "sha256": row_sha}, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            current_head = row_sha
            if stage == "proposal" and route_status(events) == "ADAPTATION_SEARCH_CONTINUES":
                events.pop("adaptation_decision")
            if stage == "prior_artifact":
                events.pop("prior_artifact_decision", None)
            events[stage] = record
        result = {"status": route_status(events), "record": METHOD_ROUTE}
        if result["status"] == "WAITING_SELECTION_APPROVAL":
            result.update(
                selection=events["selection"],
                decision_options=["Approve selection", "Stop or revise selection"],
                next_action="Present the complete label inventory, method, tissue, scale, prior-artifact disclosure, and adaptation route to the user. Stop here and wait for the user decision. After task intake, unannotated specimen pixels and overviews may be inspected; do not inspect annotations, references, checkpoint inventories, prior runs, reports, predictions, or caches before approval.",
            )
        if result["status"] == "WAITING_PRIOR_ARTIFACT_DECISION":
            result.update(
                prior_artifacts=pending_prior_artifacts(events),
                decision_options=[
                    "Allow use of reported prior artifact(s)",
                    "Continue without using reported prior artifact(s)",
                    "Stop",
                ],
                next_action="Report what the prior artifact is, what it was trained on or generated from, and how it might be used. Stop and wait for the user decision before reading or using it.",
            )
        if result["status"] == "WAITING_CHECKPOINT_DECISION":
            result.update(
                checkpoint=events["checkpoint"],
                decision_options=["Use existing checkpoint", "Investigate adaptation", "Stop"],
                next_action="Present the verified label coverage and adaptation assessment before accepting the checkpoint.",
            )
        if result["status"] == "WAITING_ADAPTATION_DECISION":
            proposal, checkpoint = events["proposal"], events["checkpoint"]
            options = ["Keep searching", "Stop"]
            if checkpoint.get("status") == "not_required" or checkpoint_usable(checkpoint):
                options.insert(0, "Use existing checkpoint with disclosed limitations")
            if proposal["outcome"] == "viable":
                options.insert(0, "Proceed with proposed adaptation")
            elif proposal["outcome"] == "blocked" and proposal.get("verification_step"):
                options.insert(0, "Verify this dataset")
            result.update(
                proposal=proposal,
                checkpoint=checkpoint,
                decision_options=options,
                unsupported_adaptation_endpoints=proposal_limitations(proposal, checkpoint),
                existing_checkpoint_limitations=checkpoint_limitations(checkpoint),
                next_action="Present the proposal, each endpoint's plan, any limitations and the user choices. Wait for the decision before fitting or accepting the existing checkpoint.",
            )
        if result["status"] == "WAITING_ADAPTED_CHECKPOINT_DECISION":
            checkpoint = events["adapted_checkpoint"]
            result.update(
                checkpoint=checkpoint,
                limited_endpoints=checkpoint_limitations(checkpoint),
                decision_options=(
                    ["Use adapted checkpoint", "Stop or revise adaptation"]
                    if checkpoint_usable(checkpoint)
                    else ["Stop or revise adaptation"]
                ),
                next_action="Present the fitted checkpoint, per-endpoint validation and unresolved limitations before execution.",
            )
        if result["status"] == "ADAPTATION_SEARCH_CONTINUES":
            result["next_action"] = (
                "Continue research within the locked route and record a revised proposal; fitting still requires authorization."
            )
        if result["status"] == "ADAPTATION_AUTHORIZED" and current_route(events):
            result["next_action"] = (
                "Complete authorized fitting stages and record the fitted checkpoint and validation."
                if "training_execution" in events
                else "Download and fit only the approved supervision using run-adaptation."
            )
        if result["status"] == "ADAPTATION_RESEARCH_REQUIRED":
            result["next_action"] = (
                "Record a proposal before any final decision: viable or blocked adaptation research, "
                "or not_needed with retained endpoints when the existing checkpoint is sufficient. "
                "Present the proposal and limitations in the conversation and wait for the user decision."
            )
        if result["status"] in ("WAITING_USER", "ADAPTATION_BLOCKED"):
            proposal = events["proposal"]
            result["proposal"] = proposal
            result["checkpoint_shortfall"] = events["checkpoint"]["shortfall"]
            result["decision_options"] = ["Keep searching", "Stop adaptation"]
            result["next_action"] = (
                "Report the findings, their impact, and the available choices in the conversation."
            )
            if result["status"] == "WAITING_USER":
                result["decision_options"].insert(0, "Proceed with this proposal")
                result["approval_request"] = (
                    f"{result['checkpoint_shortfall']} {proposal['approach']} "
                    "Would you like to proceed with this proposal, keep searching, "
                    "or stop adaptation?"
                )
            elif proposal.get("verification_step"):
                result["decision_options"].insert(0, "Verify this dataset")
        if route_version(events) is not None and route_version(events) >= 4:
            request = pending_request(events, current_head)
            if request is not None:
                result["approval_request"] = request
                labels = [option["label"] for option in request["options"]]
                if (result["status"] == "WAITING_ADAPTATION_DECISION"
                        and events["proposal"].get("outcome") == "blocked"
                        and events["proposal"].get("verification_step")
                        and "Verify this dataset" not in labels):
                    labels.insert(0, "Verify this dataset")
                result["decision_options"] = labels
        return result


def require_adaptation_authorization(root):
    path = root / METHOD_ROUTE
    need(path.is_file() and not path.is_symlink(), "No adaptation authorization is recorded")
    with path.open(encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        events, _ = read_route(root, stream)
    status = route_status(events)
    need(
        latest_route(events), "New fitting requires the current per-endpoint method route and user decisions"
    )
    need("catalog_models" in events["selection"], "New fitting requires catalog-bound model selection")
    need(status == "ADAPTATION_AUTHORIZED", f"Method route is {status}")
    return {"status": status, "method_id": events["proposal"]["method_id"]}


def require_publishable_route(root):
    """Require a current route with verified user approvals before publication."""
    root = Path(root).resolve()
    frozen = read(root / "method_plan.frozen.json")
    plan = frozen.get("plan") if isinstance(frozen, dict) else None
    need(isinstance(plan, dict), "Cannot verify the frozen method plan for publication")
    route = plan.get("method_route")
    need(
        isinstance(route, dict) and route.get("path") == METHOD_ROUTE,
        "Publication requires an independently selected method route",
    )
    with receipt(root, route).open(encoding="utf-8") as stream:
        events, _ = read_route(root, stream)
    need(
        latest_route(events),
        "Historical or legacy routes are read-only and cannot publish; require the current route",
    )
    status = route_status(events)
    need(
        status in ("CHECKPOINT_RESOLVED", "ADAPTED_CHECKPOINT_RESOLVED"),
        f"Method route is {status} and cannot publish",
    )
    need(
        isinstance(events["selection"].get("workflow_release"), str),
        "Publication requires a method route bound to a verified workflow release",
    )
    require_method_route(root, plan, new_plan=True)
    return {"status": status, "method_route": route}


def require_method_route(root, plan, *, new_plan=False, for_execution=True):
    route = plan.get("method_route")
    need(
        isinstance(route, dict) and route.get("path") == METHOD_ROUTE,
        "New pathology execution requires an independently selected method route",
    )
    with receipt(root, route).open(encoding="utf-8") as stream:
        events, _ = read_route(root, stream)
    if for_execution or new_plan:
        need(
            latest_route(events),
            "New method plans and execution require the current per-endpoint method selection and user decisions",
        )
    status = route_status(events)
    resolved = (
        ("CHECKPOINT_RESOLVED", "ADAPTED_CHECKPOINT_RESOLVED")
        if current_route(events)
        else ("CHECKPOINT_RESOLVED", "ADAPTATION_AUTHORIZED")
    )
    need(status in resolved, f"Method route is {status}")
    selected = events["selection"]
    if latest_route(events):
        need(
            isinstance(selected.get("workflow_release"), str)
            and SHA256_RE.fullmatch(selected["workflow_release"]),
            "Current method plans require the verified workflow release recorded at selection",
        )
        need(
            plan.get("workflow_release") == selected["workflow_release"],
            "Plan workflow_release differs from the verified selection release",
        )
    if new_plan or "harness_revision" in plan:
        need("catalog_models" in selected, "New plans require a catalog-bound model selection")
        if "model" in plan:
            need(
                list(catalog_selection(plan["model"])) == selected["catalog_models"],
                "Plan model differs from the selected catalog model",
            )
    need(
        selected["task_intake"]["sha256"] == plan["task_intake"]["sha256"],
        "Method route belongs to a different task intake",
    )
    endpoints = {entry["id"]: entry for entry in plan["endpoints"]}
    need(
        {key: entry["requested_finding"] for key, entry in endpoints.items()} == selected["endpoints"],
        "Plan endpoint definitions differ from the selected method route",
    )
    scale = plan["scale"]
    need(
        scale["model_mpp"] == selected["model_mpp"]
        and all(
            actual >= minimum
            for actual, minimum in zip(scale["physical_context_um"], selected["physical_context_um"])
        ),
        "Plan sampling or context differs from the independently selected requirements",
    )
    checkpoint = events["checkpoint"]
    if current_route(events):
        if status == "ADAPTED_CHECKPOINT_RESOLVED":
            need(
                plan["purpose"] == "adaptation" and plan["method_id"] == events["proposal"]["method_id"],
                "Plan differs from the authorized adaptation",
            )
            checkpoint = events["adapted_checkpoint"]
        else:
            need(
                plan["purpose"] == "baseline" and plan["method_id"] == selected["method_id"],
                "Plan differs from the independently selected method",
            )
        if checkpoint.get("status") == "not_required":
            need(
                plan["method_kind"] == "retrieval" and not plan.get("inference_model"),
                "This model-backed plan needs a compatible checkpoint",
            )
            return
        weights = plan.get("inference_model")
        receipt(root, weights)
        need(weights["sha256"] == checkpoint["sha256"], "Plan uses a different checkpoint")
        limitations = checkpoint_limitations(checkpoint)
        for key, entry in endpoints.items():
            review = checkpoint["endpoint_review"][key]
            need(
                entry["supported"] == usable_endpoint(review),
                f"Plan support differs from verified endpoint coverage for {key}",
            )
            if entry["supported"]:
                need(
                    entry["output_label"] == review["output_label"],
                    f"Plan output label differs from verified checkpoint for {key}",
                )
            if key in limitations:
                need(text(entry.get("limitation")), f"Plan must disclose the accepted limitation for {key}")
                need(
                    all(value in entry["limitation"] for value in endpoint_limitations(checkpoint, key)),
                    f"Plan limitation differs from the accepted checkpoint review for {key}",
                )
        return
    if status == "ADAPTATION_AUTHORIZED":
        need(
            plan["purpose"] == "adaptation" and plan["method_id"] == events["proposal"]["method_id"],
            "Plan differs from the authorized adaptation",
        )
        receipt(root, plan.get("inference_model"))
    else:
        need(
            plan["purpose"] == "baseline" and plan["method_id"] == selected["method_id"],
            "Plan differs from the independently selected method",
        )
        if checkpoint["status"] == "compatible":
            need(
                all(
                    entry["supported"] and entry["output_label"] == checkpoint["output_labels"][key]
                    for key, entry in endpoints.items()
                ),
                "Plan does not deliver the verified checkpoint labels",
            )
            weights = plan.get("inference_model")
            receipt(root, weights)
            need(weights["sha256"] == checkpoint["sha256"], "Plan uses a different checkpoint")
        else:
            need(
                plan["method_kind"] == "retrieval" and not plan.get("inference_model"),
                "This model-backed plan needs a compatible checkpoint",
            )
