"""Validate label-driven data-catalog review before locking a method selection.

New selections must document the catalog searches they ran, the candidate datasets
they reviewed, and why target-organ supervision was accepted or rejected. This
prevents a native checkpoint from being locked before relevant target-organ
supervision has been considered.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pathology_evidence import need, text

CATALOG_PATH = Path(__file__).resolve().parent.parent / "data_catalog" / "datasets.json"
CANDIDATE_TEXT_FIELDS = (
    "name",
    "tissue",
    "stain",
    "labels",
    "geometry",
    "scale",
    "access",
    "license",
    "overlap",
    "reason",
)
ORGAN_SCOPES = ("multi_organ", "organ_specific")
ORGAN_DECISIONS = ("adapt", "retain_native", "no_eligible_dataset")
GENERIC_TOKENS = {
    "and",
    "cell",
    "cells",
    "for",
    "from",
    "label",
    "labels",
    "nuclear",
    "nuclei",
    "nucleus",
    "other",
    "the",
    "tissue",
    "unlabeled",
    "unlabelled",
    "unknown",
    "with",
}
SCALE_SYNONYMS = {
    "nuclear": ("nuclear", "nucleus", "nuclei", "cell", "cells"),
    "cell": ("cell", "cells", "cellular", "nuclear", "nucleus", "nuclei"),
    "structure": ("structure", "structures", "gland", "glands", "duct", "ducts"),
    "wsi": ("wsi", "whole-slide", "whole slide", "slide"),
}

def _tokens(value):
    return {
        token
        for token in re.findall(r"[a-z0-9]+", str(value).casefold())
        if len(token) >= 3
    }


def _significant_tokens(value):
    return _tokens(value) - GENERIC_TOKENS


def _catalog_entries():
    try:
        entries = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Could not read the pathology data catalog") from exc
    need(isinstance(entries, list) and entries, "Pathology data catalog is empty")
    return entries


def _record_text(record):
    return " ".join(
        [
            str(record.get("name", "")),
            str(record.get("description", "")),
            str(record.get("tissue", "")),
            str(record.get("stain", "")),
            " ".join(str(value) for value in (record.get("schema") or {}).values()),
        ]
    ).casefold()


def _request_scales(request):
    scales = []
    if text(request.get("task_scale")):
        scales.append(request["task_scale"])
    if isinstance(request.get("task_scales"), list):
        scales.extend(request["task_scales"])
    return list(dict.fromkeys(str(scale) for scale in scales))


def relevant_catalog_entries(request):
    """Return catalog records relevant to the target organ and requested output."""
    organ = request.get("target_organ") or request.get("organ") or ""
    organ_tokens = _significant_tokens(organ)
    label_tokens = set()
    for label in request.get("required_labels") or []:
        label_tokens.update(_significant_tokens(label))
    scales = _request_scales(request)
    scale_tokens = set()
    for scale in scales:
        scale_tokens.update(SCALE_SYNONYMS.get(scale, (scale,)))
    relevant = []
    for record in _catalog_entries():
        tissue = str(record.get("tissue", "")).casefold()
        tissue_tokens = _tokens(tissue)
        if organ_tokens:
            organ_match = organ_tokens <= tissue_tokens
        else:
            organ_match = "multi" in tissue_tokens and "organ" in tissue_tokens
        if not organ_match:
            continue
        haystack = _record_text(record)
        task_match = not scales or any(term in haystack for term in scale_tokens)
        label_match = bool(label_tokens and any(term in haystack for term in label_tokens))
        if task_match or label_match:
            relevant.append(record)
    return sorted(relevant, key=lambda item: item["name"].casefold())


def _catalog_names():
    return {str(item["name"]).casefold(): item for item in _catalog_entries()}


def _coverage_tokens(request):
    organ = request.get("target_organ") or request.get("organ") or ""
    required = set(_tokens(organ)) | {
        token for label in (request.get("required_labels") or []) for token in _tokens(label)
    }
    return required


def _candidate_tissue_matches(candidate, request):
    organ = request.get("target_organ") or request.get("organ") or ""
    organ_tokens = _significant_tokens(organ)
    tissue_tokens = _tokens(candidate.get("tissue", ""))
    if not organ_tokens:
        return False
    if "multi" in tissue_tokens and "organ" in tissue_tokens:
        return False
    return bool(organ_tokens & tissue_tokens)


def _validate_searched_terms(review, request):
    terms = review.get("searched_terms")
    need(
        isinstance(terms, list)
        and terms
        and all(text(term) for term in terms),
        "data_catalog_review.searched_terms must list the non-empty catalog searches performed",
    )
    combined_tokens = set()
    combined_text = " ".join(terms).casefold()
    for term in terms:
        combined_tokens.update(_tokens(term))
    missing = sorted(_coverage_tokens(request) - combined_tokens)
    need(
        not missing,
        "data_catalog_review.searched_terms must include the target organ and every requested label; missing: "
        + ", ".join(missing),
    )
    for scale in _request_scales(request):
        synonyms = SCALE_SYNONYMS.get(scale, (scale,))
        need(
            any(term in combined_text for term in synonyms),
            f"data_catalog_review.searched_terms must include a search term for requested output scale: {scale}",
        )


def _validate_candidates(review, request, endpoint_ids):
    candidates = review.get("candidates")
    need(
        isinstance(candidates, list) and candidates,
        "data_catalog_review.candidates must record the dataset candidates reviewed",
    )
    seen = set()
    normalized = {}
    for index, candidate in enumerate(candidates):
        need(isinstance(candidate, dict), "Each data_catalog_review candidate must be an object")
        for field in CANDIDATE_TEXT_FIELDS:
            need(
                text(candidate.get(field)),
                f"data_catalog_review candidate {index + 1} needs non-empty {field}",
            )
        name = candidate["name"].strip().casefold()
        need(name not in seen, f"Duplicate data_catalog_review candidate: {candidate['name']}")
        seen.add(name)
        eligible = candidate.get("training_eligible")
        need(
            type(eligible) is bool,
            f"data_catalog_review candidate {candidate['name']} needs boolean training_eligible",
        )
        if eligible:
            mapped = candidate.get("endpoint_ids")
            need(
                isinstance(mapped, list)
                and mapped
                and all(text(item) and item in endpoint_ids for item in mapped),
                f"Training-eligible candidate {candidate['name']} must map non-empty endpoint_ids from the selection",
            )
            candidate = {**candidate, "endpoint_ids": mapped}
        normalized[name] = candidate
    catalog = _catalog_names()
    missing = [
        record["name"]
        for record in relevant_catalog_entries(request)
        if record["name"].strip().casefold() not in seen
    ]
    need(
        not missing,
        "data_catalog_review is missing relevant catalog entries: "
        + ", ".join(missing)
        + ". Review each entry before locking the method selection.",
    )
    restricted = {
        str(name).strip().casefold()
        for name in (request.get("prohibited_training_datasets") or [])
        if text(name)
    }
    for name, candidate in normalized.items():
        if candidate["training_eligible"]:
            need(
                name not in restricted,
                f"Training-eligible candidate {candidate['name']} is prohibited for training by the task request",
            )
    return normalized, catalog


def _validate_organ_specific_review(review, request, candidates):
    organ_review = review.get("organ_specific_review")
    need(
        isinstance(organ_review, dict),
        "data_catalog_review.organ_specific_review must document why organ-specific supervision is accepted or rejected",
    )
    for field in ("model_scope", "decision", "rationale"):
        need(
            text(organ_review.get(field)),
            f"organ_specific_review needs non-empty {field}",
        )
    need(
        organ_review["model_scope"] in ORGAN_SCOPES,
        "organ_specific_review.model_scope must be multi_organ or organ_specific",
    )
    need(
        organ_review["decision"] in ORGAN_DECISIONS,
        "organ_specific_review.decision must be adapt, retain_native or no_eligible_dataset",
    )
    listed = organ_review.get("catalog_candidates")
    need(
        isinstance(listed, list) and all(text(name) for name in listed),
        "organ_specific_review.catalog_candidates must list the training-eligible target-organ candidates reviewed",
    )
    listed = [name.strip() for name in listed]
    need(
        len({name.casefold() for name in listed}) == len(listed),
        "organ_specific_review.catalog_candidates contains duplicates",
    )
    eligible = sorted(
        candidate["name"]
        for candidate in candidates.values()
        if candidate["training_eligible"] and _candidate_tissue_matches(candidate, request)
    )
    listed_names = {name.casefold() for name in listed}
    eligible_names = {name.casefold() for name in eligible}
    need(
        listed_names == eligible_names,
        "organ_specific_review.catalog_candidates must equal the training-eligible target-organ candidates: "
        + (", ".join(eligible) if eligible else "(none)"),
    )
    decision = organ_review["decision"]
    if decision == "no_eligible_dataset":
        need(
            not eligible,
            "organ_specific_review cannot claim no eligible dataset while training-eligible target-organ candidates exist: "
            + ", ".join(eligible),
        )
    if decision == "adapt":
        need(
            bool(eligible),
            "organ_specific_review.decision is adapt but no training-eligible target-organ candidate is listed",
        )
    if decision == "retain_native" and eligible:
        rationale = organ_review["rationale"].casefold()
        missing = [name for name in eligible if name.casefold() not in rationale]
        need(
            not missing,
            "Retaining native weights must explain why each training-eligible target-organ candidate was rejected: "
            + ", ".join(missing),
        )


def validate_data_catalog_review(selection, request):
    """Require a complete label-driven data-catalog review and organ-specific rationale."""
    endpoints = selection.get("endpoints")
    need(
        isinstance(endpoints, dict) and endpoints,
        "Declare endpoints before recording the data-catalog review",
    )
    review = selection.get("data_catalog_review")
    need(
        isinstance(review, dict),
        "Method selection needs data_catalog_review with searched_terms, candidates and organ_specific_review",
    )
    request = dict(request)
    if not text(request.get("target_organ")):
        request["target_organ"] = selection.get("target_organ", "")
    if not text(request.get("organ")):
        request["organ"] = request["target_organ"]
    _validate_searched_terms(review, request)
    candidates, _ = _validate_candidates(review, request, set(endpoints))
    _validate_organ_specific_review(review, request, candidates)
