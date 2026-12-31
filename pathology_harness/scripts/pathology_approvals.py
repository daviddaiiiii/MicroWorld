"""Hash-bound human approval checks for the pathology method route.

Decision commands must not accept an agent-authored string as proof of user
approval.  For route version 4, the harness derives a deterministic request
code from the pending route state, requires a matching user-role message in the
Paseo transcript, and records that message's identity and digest in the route
ledger.  Route verification re-checks the binding without needing the
transcript; only recording a new decision reads the transcript.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from pathology_checkpoints import checkpoint_limitations, checkpoint_usable, proposal_limitations
from pathology_evidence import GateError, digest, need, text

APPROVAL_STAGES = (
    "selection_decision",
    "checkpoint_decision",
    "approval",
    "adaptation_decision",
    "adapted_decision",
)
DECISION_TERMS = {
    "approve": "APPROVE",
    "stop": "STOP",
    "proceed_with_adaptation": "PROCEED_WITH_ADAPTATION",
    "use_existing": "USE_EXISTING",
    "decline_adaptation_and_use_existing": "DECLINE_ADAPTATION_AND_USE_EXISTING",
    "keep_searching": "KEEP_SEARCHING",
    "use_adapted": "USE_ADAPTED",
}
DECISION_LABELS = {
    ("selection_decision", "approve"): "Approve selection",
    ("selection_decision", "stop"): "Stop or revise selection",
    ("checkpoint_decision", "use_existing"): "Use existing checkpoint",
    ("checkpoint_decision", "research"): "Investigate adaptation",
    ("checkpoint_decision", "stop"): "Stop",
    ("approval", "proceed_with_adaptation"): "Proceed with proposed adaptation",
    ("adaptation_decision", "decline_adaptation_and_use_existing"):
        "Decline adaptation and use existing checkpoint with disclosed limitations",
    ("adaptation_decision", "use_existing"): "Use existing checkpoint with disclosed limitations",
    ("adaptation_decision", "keep_searching"): "Keep searching",
    ("adaptation_decision", "stop"): "Stop",
    ("adapted_decision", "use_adapted"): "Use adapted checkpoint",
    ("adapted_decision", "stop"): "Stop or revise adaptation",
}


def _decision(record, stage):
    if stage == "approval":
        return record.get("decision", "proceed_with_adaptation")
    return record.get("decision")


def _accepted(record):
    accepted = record.get("accepted_limitations", [])
    need(
        isinstance(accepted, list) and all(text(item) for item in accepted),
        "accepted_limitations must be a list of endpoint IDs",
    )
    return accepted


def _required_limitations(events, stage, decision):
    if stage == "approval":
        return proposal_limitations(events["proposal"], events["checkpoint"])
    if stage == "adaptation_decision" and decision in ("use_existing", "decline_adaptation_and_use_existing"):
        checkpoint = events["checkpoint"]
        if checkpoint.get("status") != "not_required":
            need(checkpoint_usable(checkpoint), "No verified usable existing checkpoint is available")
        return sorted(
            set(checkpoint_limitations(checkpoint))
            | set(proposal_limitations(events["proposal"], checkpoint))
        )
    if stage == "adapted_decision" and decision == "use_adapted":
        return checkpoint_limitations(events["adapted_checkpoint"])
    return []


def _pending_options(events):
    """Return (context, options) for the pending user decision, if any."""
    version = events.get("selection", {}).get("route_version", 3)
    if "selection" not in events:
        return None, []
    if "selection_decision" not in events:
        return (
            {"selection_sha256": digest(events["selection"])},
            [
                {"stage": "selection_decision", "decision": "approve"},
                {"stage": "selection_decision", "decision": "stop"},
            ],
        )
    if "proposal" in events and "adaptation_decision" not in events and "approval" not in events:
        proposal, checkpoint = events["proposal"], events["checkpoint"]
        options = []
        if proposal.get("outcome") == "viable":
            options.append({"stage": "approval", "decision": "proceed_with_adaptation"})
        if checkpoint.get("status") == "not_required" or checkpoint_usable(checkpoint):
            if version >= 4 and proposal.get("outcome") == "viable":
                options.append({"stage": "adaptation_decision", "decision": "decline_adaptation_and_use_existing"})
            elif proposal.get("outcome") != "viable" or version < 4:
                options.append({"stage": "adaptation_decision", "decision": "use_existing"})
        options.append({"stage": "adaptation_decision", "decision": "keep_searching"})
        options.append({"stage": "adaptation_decision", "decision": "stop"})
        return (
            {
                "proposal_sha256": digest(proposal),
                "checkpoint_record_sha256": digest(checkpoint),
                "checkpoint_sha256": checkpoint.get("sha256") or digest(checkpoint),
            },
            options,
        )
    if "adapted_checkpoint" in events and "adapted_decision" not in events:
        checkpoint = events["adapted_checkpoint"]
        return (
            {
                "adapted_checkpoint_record_sha256": digest(checkpoint),
                "adapted_checkpoint_sha256": checkpoint.get("sha256") or digest(checkpoint),
                "checkpoint_sha256": checkpoint.get("sha256") or digest(checkpoint),
            },
            [
                {"stage": "adapted_decision", "decision": "use_adapted"},
                {"stage": "adapted_decision", "decision": "stop"},
            ],
        )
    return None, []


def _approval_hashes(events):
    selection = events.get("selection")
    proposal = events.get("proposal")
    checkpoint = events.get("adapted_checkpoint") or events.get("checkpoint")
    hashes = {}
    if selection is not None:
        hashes["selection_sha256"] = digest(selection)
    if proposal is not None:
        hashes["proposal_sha256"] = digest(proposal)
    if checkpoint is not None:
        hashes["checkpoint_record_sha256"] = digest(checkpoint)
        hashes["checkpoint_sha256"] = checkpoint.get("sha256") or digest(checkpoint)
    return hashes


def pending_request(events, route_head=None):
    """Return the canonical approval request for the current route state."""
    context, options = _pending_options(events)
    if context is None:
        return None
    route_head = route_head or digest(events)
    out_options = []
    for option in options:
        decision = option["decision"]
        stage = option["stage"]
        limitations = _required_limitations(events, stage, decision)
        terms = [digest({"route_head_sha256": route_head, "context": context, "stage": stage,
                         "decision": decision, "accepted_limitations": sorted(limitations)})[:12],
                 DECISION_TERMS[decision]]
        terms.extend("ACCEPT:" + endpoint for endpoint in sorted(limitations))
        out_options.append(
            {
                "stage": stage,
                "decision": decision,
                "label": DECISION_LABELS[(stage, decision)],
                "required_terms": terms,
                "accepted_limitations": sorted(limitations),
            }
        )
    request_id = digest(
        {
            "schema_version": 2,
            "purpose": "microworld-human-approval",
            "route_head_sha256": route_head,
            "hashes": _approval_hashes(events),
            "context": context,
            "options": [
                {key: option[key] for key in ("stage", "decision", "accepted_limitations")}
                for option in out_options
            ],
        }
    )
    code = request_id[:12]
    for option in out_options:
        option["required_terms"][0] = code
    return {
        "request_id": request_id,
        "code": code,
        "route_head_sha256": route_head,
        "hashes": _approval_hashes(events),
        "options": out_options,
        "instruction": (
            "Present these options, hashes, limitations and required reply terms to the user. The user must "
            "reply in the conversation with the code, the chosen decision term, and ACCEPT:<endpoint> for "
            "every listed limitation. Then run the matching decision command without --approval; "
            "authorization is verified from that user-role transcript message."
        ),
    }


def _normalize(value):
    return " ".join(str(value).casefold().split())


def _contains_terms(content, terms):
    normalized = _normalize(content)
    for term in terms:
        needle = _normalize(term)
        if not re.search(r"(?<![a-z0-9_])" + re.escape(needle) + r"(?![a-z0-9_])", normalized):
            return False
    return True


def _paseo_executable():
    candidates = [
        "/Applications/Paseo.app/Contents/Resources/bin/paseo",
        str(Path.home() / ".local" / "bin" / "paseo"),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("paseo")


def _paseo_user_messages():
    agent = os.environ.get("PASEO_AGENT_ID")
    need(
        text(agent),
        "No trusted user transcript is configured. Run this decision in the active Paseo session "
        "or configure a human approval UI; an agent-authored --approval string is not accepted.",
    )
    executable = _paseo_executable()
    need(executable, "The Paseo CLI is unavailable; cannot verify the user's approval message")
    result = subprocess.run(
        [executable, "--json", "agent", "logs", agent, "--tail", "10000"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    need(result.returncode == 0, "Could not read the Paseo conversation transcript")
    try:
        payload = json.loads(result.stdout)
    except ValueError as exc:
        raise ValueError("Paseo returned an invalid transcript") from exc
    items = payload.get("items") if isinstance(payload, dict) else payload
    need(isinstance(items, list), "Paseo returned an invalid transcript")
    out = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("type") != "user_message":
            continue
        content = item.get("text")
        if not text(content):
            continue
        ident = item.get("messageId") or item.get("clientMessageId")
        if not text(ident):
            ident = "paseo-user-" + str(index) + "-" + hashlib.sha256(content.encode()).hexdigest()[:12]
        out.append(
            {
                "id": str(ident),
                "role": "user",
                "content": content,
                "source": "paseo_transcript",
            }
        )
    return out


def load_user_messages():
    """Return user-role transcript messages from the trusted approval source."""
    return _paseo_user_messages()


def _find_option(options, stage, decision):
    matches = [
        option
        for option in options
        if option["stage"] == stage and option["decision"] == decision
    ]
    need(
        len(matches) == 1,
        f"No pending user approval matches {stage}/{decision}; present the current gate prompt first",
    )
    return matches[0]


def _used_turns(events, used_turn_ids=None):
    used = set(used_turn_ids or ())
    for row in events.values():
        if isinstance(row, dict) and isinstance(row.get("user_approval"), dict):
            turn = row["user_approval"].get("user_turn_id")
            if text(turn):
                used.add(turn)
    return used


CURRENT_APPROVAL_SCHEMA = 3


def bind_user_approval(root, events, stage, record, route_head=None, used_turn_ids=None):
    """Populate record with proof of a real user-role approval message."""
    version = events.get("selection", {}).get("route_version", 0)
    need(
        version >= 4,
        "Transcript-bound approval is required for new routes",
    )
    if stage == "approval" and events.get("proposal", {}).get("outcome") != "viable":
        raise GateError("Blocked research or a no-adaptation proposal cannot authorize fitting")
    request = pending_request(events, route_head)
    need(request is not None, "There is no pending approval request")
    decision = _decision(record, stage)
    option = _find_option(request["options"], stage, decision)
    accepted = _accepted(record)
    limitations = option["accepted_limitations"]
    need(
        sorted(accepted) == limitations and len(set(accepted)) == len(accepted),
        f"User decision must explicitly acknowledge these limited or unsupported endpoints: {limitations}",
    )
    terms = list(option["required_terms"])
    messages = load_user_messages()
    used = _used_turns(events, used_turn_ids)
    matches = [
        message
        for message in messages
        if message.get("role") == "user"
        and message.get("id") not in used
        and _contains_terms(message.get("content", ""), terms)
    ]
    need(
        bool(matches),
        "No user-role transcript message contains the approval code and required terms. "
        "Ask the user to reply with: " + " ".join(terms),
    )
    message = matches[-1]
    content = message.get("content", "")
    current = version >= 6
    need(
        not current or "user_authorization" not in record,
        "Current routes do not accept free-text user_authorization; only verified user_approval is valid",
    )
    proof = {
        "schema_version": CURRENT_APPROVAL_SCHEMA if current else 2,
        "request_id": request["request_id"],
        "code": request["code"],
        "route_head_sha256": request["route_head_sha256"],
        "hashes": request["hashes"],
        "decision": decision,
        "accepted_limitations": sorted(accepted),
        "required_terms": terms,
        "user_turn_id": message["id"],
        "user_message_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "source": message.get("source", "trusted_user_transcript"),
    }
    if current:
        # Current routes retain only the verified user_approval proof; free-text
        # user_authorization is not a deciding field and is never stored.
        updated = {key: value for key, value in record.items() if key != "user_authorization"}
        updated["user_approval"] = proof
    else:
        updated = {**record, "user_authorization": content, "user_approval": proof}
    if stage == "approval":
        updated["decision"] = decision
    return updated


def _validate_current_user_approval(request, stage, record, option, decision):
    need(
        "user_authorization" not in record,
        "Current routes do not accept free-text user_authorization; only verified user_approval is valid",
    )
    proof = record.get("user_approval")
    need(isinstance(proof, dict), "Route decision requires verified user_approval evidence")
    need(
        proof.get("schema_version") == CURRENT_APPROVAL_SCHEMA,
        "Route decision requires current user_approval evidence",
    )
    accepted = _accepted(record)
    need(
        proof.get("request_id") == request["request_id"], "Approval is for a different pending request"
    )
    need(proof.get("code") == request["code"], "Approval code does not match the pending request")
    need(
        proof.get("route_head_sha256") == request["route_head_sha256"],
        "Approval is bound to a different route head",
    )
    need(
        proof.get("hashes") == request["hashes"],
        "Approval hashes do not match the pending proposal or checkpoint",
    )
    need(proof.get("decision") == decision, "Approval decision differs from the recorded decision")
    need(
        proof.get("accepted_limitations") == sorted(accepted),
        "Approval limitations differ from the recorded decision",
    )
    need(
        proof.get("required_terms") == option["required_terms"],
        "Approval terms differ from the pending request",
    )
    turn = proof.get("user_turn_id")
    need(text(turn), "Approval lacks a user turn ID")
    digest_value = proof.get("user_message_sha256")
    need(
        isinstance(digest_value, str) and re.fullmatch(r"[0-9a-f]{64}", digest_value),
        "Approval lacks a valid user message digest",
    )
    need(text(proof.get("source")), "Approval lacks its verified transcript source")


def validate_user_approval(events, stage, record, route_head=None, used_turn_ids=None):
    """Re-validate the hash-bound proof recorded in a route event."""
    version = events.get("selection", {}).get("route_version", 0)
    if version < 4 or stage not in APPROVAL_STAGES:
        return
    request = pending_request(events, route_head)
    need(request is not None, "Approval was recorded without a pending request")
    decision = _decision(record, stage)
    option = _find_option(request["options"], stage, decision)
    accepted = _accepted(record)
    need(
        sorted(accepted) == option["accepted_limitations"] and len(set(accepted)) == len(accepted),
        f"User decision must explicitly acknowledge these limited or unsupported endpoints: {option['accepted_limitations']}",
    )
    if version >= 6:
        _validate_current_user_approval(request, stage, record, option, decision)
        turn = record["user_approval"]["user_turn_id"]
        need(turn not in _used_turns(events, used_turn_ids), "Approval user turn was already consumed")
        return
    content = record.get("user_authorization")
    need(text(content), "Approval must contain the verified user message")
    need(
        _contains_terms(content, option["required_terms"]),
        "Recorded user message does not contain the approval code and required terms",
    )
    proof = record.get("user_approval")
    need(isinstance(proof, dict), "Route decision requires verified user_approval evidence")
    need(proof.get("schema_version") == 2, "Route decision requires current user_approval evidence")
    expected_hash = hashlib.sha256(content.encode()).hexdigest()
    need(proof.get("request_id") == request["request_id"], "Approval is for a different pending request")
    need(proof.get("code") == request["code"], "Approval code does not match the pending request")
    need(proof.get("route_head_sha256") == request["route_head_sha256"], "Approval is bound to a different route head")
    need(proof.get("hashes") == request["hashes"], "Approval hashes do not match the pending proposal or checkpoint")
    need(proof.get("decision") == decision, "Approval decision differs from the recorded decision")
    need(
        proof.get("accepted_limitations") == sorted(accepted),
        "Approval limitations differ from the recorded decision",
    )
    turn = proof.get("user_turn_id")
    need(text(turn), "Approval lacks a user turn ID")
    need(turn not in _used_turns(events, used_turn_ids), "Approval user turn was already consumed")
    need(proof.get("user_message_sha256") == expected_hash, "Approval message digest changed")
    need(
        all(_contains_terms(content, [term]) for term in option["required_terms"]),
        "Approval message lacks a required term",
    )
