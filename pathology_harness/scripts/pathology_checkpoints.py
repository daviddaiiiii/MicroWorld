"""Validate catalog model IDs, checkpoint coverage and adaptation evidence per endpoint."""

from pathlib import Path

from pathology_evidence import need, text
from pathology_setup import SHA256_RE


def route_fields(record, fields):
    for field in fields:
        need(text(record.get(field)), f"Method route needs {field}")


CATALOG_PATH = Path(__file__).resolve().parent.parent / "model_catalog.md"


def catalog_selection(model):
    """Resolve only listed families and explicit aliases, including encoder + MIL pairs."""
    need(text(model), "Declare a catalog model ID")
    ids = {}
    group = None
    family = None
    for line in CATALOG_PATH.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            group = line[3:]
            family = None
        elif line.startswith("### "):
            family = line[4:].split(" (", 1)[0].strip()
            need(family and family.casefold() not in ids, "Invalid or duplicate catalog model heading")
            ids[family.casefold()] = (family, group)
        elif line.startswith("**Selection aliases:** "):
            need(family, "Model aliases require a catalog heading")
            for alias in line.split("** ", 1)[1].split(","):
                need(
                    alias.strip() and alias.strip().casefold() not in ids, "Invalid or duplicate model alias"
                )
                ids[alias.strip().casefold()] = (family, group)
    parts = [ids.get(part.strip().casefold()) for part in model.split("+")]
    need(all(parts), "Select only pathology models listed in model_catalog.md")
    if len(parts) != 1:
        need(
            [group for _, group in parts] == ["Foundation Models", "MIL Models"],
            "Use a listed foundation model + a listed MIL head",
        )
    return tuple(name for name, _ in parts)


MATCH_FIELDS = ("label", "boundary", "tissue", "stain", "sampling", "context", "validation")
MATCH_STATES = ("matched", "limited", "missing", "unknown")


def checkpoint_coverage(record, selection):
    review = record.get("endpoint_review")
    need(
        isinstance(review, dict) and review.keys() == selection["endpoints"].keys(),
        "Review checkpoint supervision separately for every selected endpoint",
    )
    for endpoint, item in review.items():
        need(isinstance(item, dict), f"Checkpoint review needs an object for {endpoint}")
        need(
            all(item.get(field) in MATCH_STATES for field in MATCH_FIELDS),
            f"Checkpoint review needs label, boundary, tissue, stain, sampling, context and validation matches for {endpoint}",
        )
        route_fields(
            item,
            ("training_labels", "training_domain", "validation_evidence", "evidence", "adaptation_candidate"),
        )
        if not all(item[field] == "matched" for field in MATCH_FIELDS):
            route_fields(item, ("limitation",))
        if usable_endpoint(item):
            route_fields(item, ("output_label",))
    need(
        record.get("exclusions") in ("clear", "uncertain", "blocked"),
        "Record checkpoint dataset exclusion status",
    )
    route_fields(record, ("training_provenance", "exclusion_evidence"))
    return review


def usable_endpoint(item):
    return all(
        item.get(field) == "matched" for field in ("label", "boundary", "stain", "sampling", "context")
    ) and item.get("tissue") in ("matched", "limited")


def fully_matched(item):
    return all(item[field] == "matched" for field in MATCH_FIELDS)


def checkpoint_usable(record):
    return (
        text(record.get("sha256"))
        and record.get("exclusions") != "blocked"
        and any(usable_endpoint(item) for item in record.get("endpoint_review", {}).values())
    )


def checkpoint_limitations(record):
    return sorted(
        endpoint
        for endpoint, item in record.get("endpoint_review", {}).items()
        if record.get("exclusions") != "clear" or not fully_matched(item)
    )


def endpoint_limitations(record, endpoint):
    item = record["endpoint_review"][endpoint]
    limitations = []
    if not fully_matched(item):
        limitations.append(item["limitation"])
    if record["exclusions"] != "clear":
        limitations.append(record["exclusion_evidence"])
    return limitations


def proposal_limitations(proposal, checkpoint=None):
    return sorted(
        endpoint
        for endpoint, item in proposal.get("endpoint_plan", {}).items()
        if item["strategy"] == "unsupported"
        or (
            item["strategy"] == "retain"
            and checkpoint is not None
            and endpoint in checkpoint_limitations(checkpoint)
        )
    )


def accept_limitations(record, required):
    accepted = record.get("accepted_limitations", [])
    need(
        isinstance(accepted, list)
        and all(text(item) for item in accepted)
        and len(set(accepted)) == len(accepted)
        and sorted(accepted) == required,
        f"User decision must explicitly acknowledge these limited or unsupported endpoints: {required}",
    )


def validate_current_checkpoint(record, selection):

    review = checkpoint_coverage(record, selection)
    if record["status"] == "compatible":
        need(
            record["exclusions"] == "clear" and all(fully_matched(item) for item in review.values()),
            "A compatible checkpoint needs matched target-tissue and label evidence for every endpoint; investigate adaptation for any gap",
        )
        need(
            record["output_labels"] == {key: item["output_label"] for key, item in review.items()},
            "Checkpoint output labels differ from the endpoint review",
        )
    if record["status"] == "unavailable":
        need(
            not record.get("sha256") and not any(usable_endpoint(item) for item in review.values()),
            "An unavailable checkpoint cannot provide verified usable endpoints",
        )
    if record.get("sha256"):
        need(
            isinstance(record["sha256"], str) and SHA256_RE.fullmatch(record["sha256"]),
            "Record a verified checkpoint SHA-256",
        )
        route_fields(record, ("provenance",))


def validate_current_proposal(record, events):
    selection = events["selection"]
    if "catalog_models" in selection and record.get("outcome") == "viable":
        need(
            list(catalog_selection(record["starting_model"])) == selection["catalog_models"],
            "Adaptation must retain the selected catalog model",
        )
    endpoint_plan = record.get("endpoint_plan")
    need(
        isinstance(endpoint_plan, dict) and endpoint_plan.keys() == events["selection"]["endpoints"].keys(),
        "Adaptation research must account for every selected endpoint",
    )
    datasets = record["datasets"]
    for dataset in datasets:
        need(
            type(dataset.get("training_eligible")) is bool,
            "Record whether each investigated dataset is eligible for fitting",
        )
        for concern in dataset["concerns"]:
            need(
                type(concern.get("blocks_training")) is bool,
                "Declare whether each dataset concern blocks fitting",
            )
        need(
            not dataset["training_eligible"] or not any(c["blocks_training"] for c in dataset["concerns"]),
            "A dataset with an unresolved fitting blocker cannot be training-eligible",
        )
        endpoint_ids = dataset.get("endpoint_ids")
        need(
            isinstance(endpoint_ids, list) and all(key in endpoint_plan for key in endpoint_ids),
            "Map each dataset to the endpoints it can supervise",
        )
    sources = [dataset["source"] for dataset in datasets]
    need(len(sources) == len(set(sources)), "Use a unique source name for each dataset")
    for endpoint, item in endpoint_plan.items():
        need(
            isinstance(item, dict) and item.get("strategy") in ("adapt", "retain", "unsupported"),
            f"Choose adapt, retain or unsupported for {endpoint}",
        )
        route_fields(item, ("evidence",))
        if item["strategy"] == "adapt":
            matching = item.get("datasets")
            need(
                isinstance(matching, list) and matching and all(text(source) for source in matching),
                f"Identify eligible supervision for {endpoint}",
            )
            need(
                all(
                    any(
                        dataset["source"] == source
                        and dataset["training_eligible"]
                        and endpoint in dataset["endpoint_ids"]
                        for dataset in datasets
                    )
                    for source in matching
                ),
                f"Adaptation for {endpoint} lacks eligible mapped supervision",
            )
        elif item["strategy"] == "retain":
            checkpoint = events["checkpoint"]
            need(
                checkpoint.get("status") == "not_required"
                or (
                    checkpoint_usable(checkpoint)
                    and usable_endpoint(checkpoint["endpoint_review"][endpoint])
                ),
                f"Cannot retain unsupported checkpoint endpoint {endpoint}",
            )
        else:
            route_fields(item, ("limitation",))
    adapting = any(item["strategy"] == "adapt" for item in endpoint_plan.values())
    outcome = record.get("outcome")
    if outcome == "viable":
        need(adapting, "A viable adaptation must train at least one endpoint")
    elif outcome == "not_needed":
        need(not adapting, "A no-adaptation proposal cannot schedule fitting")
        need(
            events["checkpoint"].get("status") in ("compatible", "not_required"),
            "A no-adaptation proposal requires a compatible checkpoint or a route requiring no checkpoint",
        )
        need(
            all(item["strategy"] == "retain" for item in endpoint_plan.values()),
            "A no-adaptation proposal must retain every selected endpoint",
        )
    else:
        need(not adapting, "Blocked research cannot authorize fitting")


def validate_adaptation_proposal(record):
    # Earlier proposals have no research outcome or structured dataset review.
    outcome = record.get("outcome")
    need(
        outcome in (None, "viable", "blocked", "not_needed"),
        "Adaptation outcome must be viable, blocked or not_needed",
    )
    if outcome == "blocked":
        route_fields(record, ("search_summary", "remaining_gap"))
        if "verification_step" in record:
            route_fields(record, ("verification_step",))
    else:
        route_fields(record, ("method_id", "approach", "validation"))
        if outcome == "viable":
            route_fields(record, ("starting_model", "supported_scope", "unsupported_scope"))
    datasets = record.get("datasets")
    need(
        isinstance(datasets, list) and (datasets or outcome in ("blocked", "not_needed")),
        "Describe the external supervision investigated",
    )
    for dataset in datasets:
        need(isinstance(dataset, dict), "Adaptation dataset evidence must be an object")
        route_fields(dataset, ("source", "role", "label_mapping", "license", "overlap"))
        if outcome is not None:
            route_fields(dataset, ("evidence",))
            concerns = dataset.get("concerns")
            need(isinstance(concerns, list), "List dataset concerns, or use an empty list")
            for concern in concerns:
                need(isinstance(concern, dict), "Dataset concern must be an object")
                route_fields(concern, ("finding", "impact", "resolution"))
