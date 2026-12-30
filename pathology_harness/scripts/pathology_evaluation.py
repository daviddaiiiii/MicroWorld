"""Evaluate patient-disjoint comparisons and summarize performance independently of provenance."""

import datetime as dt
from pathlib import Path

from pathology_evidence import (
    DEFAULT_REGISTRY,
    GateError,
    history,
    need,
    number,
    read,
    receipt,
    review_token,
    text,
)
from pathology_plan import check


def prediction_rows(root, ref):
    rows = read(receipt(root, ref))
    need(isinstance(rows, list) and rows, "Empty predictions")
    ids = set()
    for r in rows:
        need(
            isinstance(r, dict) and text(r.get("id")) and text(r.get("patient")),
            "Prediction needs sample and patient IDs",
        )
        need(r["id"] not in ids, "Duplicate sample ID")
        ids.add(r["id"])
        need(type(r.get("label")) is int and r["label"] in (0, 1), "Binary GT must be explicit, 0 or 1")
        need(number(r.get("score")), "Prediction score must be finite")
    need({r["label"] for r in rows} == {0, 1}, "Evaluation needs both classes")
    return rows


def metrics(rows, threshold):
    pos = [r for r in rows if r["label"] == 1]
    neg = [r for r in rows if r["label"] == 0]
    # Patient-balanced pairwise AUC and threshold metrics avoid overweighting large patients.
    counts = {}
    for r in rows:
        counts[(r["patient"], r["label"])] = counts.get((r["patient"], r["label"]), 0) + 1
    weights = lambda r: 1 / counts[(r["patient"], r["label"])]
    wp = sum(map(weights, pos))
    wn = sum(map(weights, neg))
    auc = sum(
        weights(p) * weights(n) * (1 if p["score"] > n["score"] else 0.5 if p["score"] == n["score"] else 0)
        for p in pos
        for n in neg
    ) / (wp * wn)
    sensitivity = sum(weights(r) * (r["score"] >= threshold) for r in pos) / wp
    specificity = sum(weights(r) * (r["score"] < threshold) for r in neg) / wn
    return {
        "auc": auc,
        "sensitivity": sensitivity,
        "specificity": specificity,
        "balanced_accuracy": (sensitivity + specificity) / 2,
    }


def evaluate(root, frozen):
    """Check that evidence supports an independent comparison and calculate its metrics."""
    plan = frozen["plan"]
    declared = plan.get("evaluation", {})
    need(declared.get("split_unit") == "patient", "Patient-disjoint evaluation must be declared")
    budget = declared.get("max_trials")
    need(type(budget) is int and 0 < budget <= 100, "A bounded evaluation budget must be declared")
    need(type(declared.get("require_fresh_test")) is bool, "Declare the prior-test exposure policy")
    criteria = declared.get("criteria")
    need(isinstance(criteria, list) and criteria, "Declare evaluation criteria before testing")
    endpoint_ids = {e["id"] for e in plan["endpoints"]}
    for c in criteria:
        need(
            c.get("endpoint") in endpoint_ids
            and c.get("metric") in ["auc", "sensitivity", "specificity", "balanced_accuracy", "delta_auc"],
            "Unknown evaluation criterion",
        )
        need(
            c.get("operator") in [">=", "<="] and number(c.get("threshold")) and text(c.get("rationale")),
            "Invalid evaluation criterion",
        )
    ev = read(root / "method_evaluation.json")
    need(ev.get("plan_sha256") == frozen["plan_sha256"], "Evaluation is not bound to the frozen plan")
    need(
        ev.get("registry_head_at_freeze") == frozen["registry_head"],
        "Evaluation uses a different failure-history snapshot",
    )
    try:
        need(
            dt.datetime.fromisoformat(ev["started_at"]) >= dt.datetime.fromisoformat(frozen["frozen_at"]),
            "Evaluation predates the frozen criteria",
        )
    except (ValueError, KeyError, TypeError):
        raise GateError("Evaluation timestamps must be valid ISO timestamps")
    need(
        type(ev.get("trials_used")) is int and 0 < ev["trials_used"] <= plan["evaluation"]["max_trials"],
        "Improvement budget exceeded",
    )
    need(
        ev.get("target_gt_used_for_tuning") is False,
        "Target GT tuning cannot count as independent validation",
    )
    need(ev.get("test_used_for_selection") is False, "Test set used for model selection")
    need(type(ev.get("prior_test_exposure")) is bool, "Prior test exposure must be disclosed")
    if plan["evaluation"]["require_fresh_test"]:
        need(
            not ev["prior_test_exposure"],
            "Fresh independent test required; previously examined test is development evidence",
        )
    splits = ev.get("patients", {})
    sets = []
    for k in ["train", "calibration", "test"]:
        v = splits.get(k)
        need(
            isinstance(v, list) and v and all(text(x) for x in v) and len(set(v)) == len(v),
            f"Missing or duplicate {k} patients",
        )
        sets.append(set(v))
    need(
        not (sets[0] & sets[1] or sets[0] & sets[2] or sets[1] & sets[2]),
        "Patient leakage between train/calibration/test",
    )
    receipt(root, ev.get("trained_model"))
    if plan.get("inference_model"):
        need(
            ev["trained_model"]["sha256"] == plan["inference_model"]["sha256"],
            "Evaluation uses different weights from the frozen method",
        )
    cal = read(receipt(root, ev.get("calibration_record")))
    need(
        cal.get("plan_sha256") == frozen["plan_sha256"] and cal.get("selected_before_test") is True,
        "Calibration must bind the plan and precede test evaluation",
    )
    need(
        dt.datetime.fromisoformat(cal["selected_at"]) <= dt.datetime.fromisoformat(ev["started_at"]),
        "Threshold selection occurred after test evaluation began",
    )
    need(
        cal.get("trained_model_sha256") == ev["trained_model"]["sha256"],
        "Calibration refers to a different trained model",
    )
    results = {}
    issues = []
    for endpoint in plan["endpoints"]:
        if not endpoint["supported"]:
            continue
        e = ev.get("endpoints", {}).get(endpoint["id"])
        need(isinstance(e, dict), f"Missing evaluation for {endpoint['id']}")
        need(
            text(endpoint.get("validation_label")) and e.get("label") == endpoint["validation_label"],
            "Evaluation reference label does not match the requested endpoint",
        )
        test = prediction_rows(root, e.get("predictions"))
        need({r["patient"] for r in test} <= sets[2], "Prediction patients are not in the test split")
        need(number(e.get("threshold")), "Decision threshold must be finite")
        need(
            cal.get("thresholds", {}).get(endpoint["id"]) == e["threshold"],
            "Test threshold differs from frozen calibration threshold",
        )
        m = metrics(test, e["threshold"])
        if e.get("baseline_predictions"):
            baseline = prediction_rows(root, e["baseline_predictions"])
            need(
                {(r["id"], r["patient"], r["label"]) for r in baseline}
                == {(r["id"], r["patient"], r["label"]) for r in test},
                "Baseline comparison uses different cases or labels",
            )
            m["baseline_auc"] = metrics(baseline, e["threshold"])["auc"]
            m["delta_auc"] = m["auc"] - m["baseline_auc"]
            if m["delta_auc"] < 0:
                issues.append(
                    f"{endpoint['id']} AUROC {m['auc']:.3f} is below the matched baseline {m['baseline_auc']:.3f}"
                )
        results[endpoint["id"]] = m
        criteria = [c for c in plan["evaluation"]["criteria"] if c["endpoint"] == endpoint["id"]]
        need(criteria, f"No acceptance criteria for {endpoint['id']}")
        for c in criteria:
            value = m.get(c["metric"])
            need(value is not None, "Missing measured criterion: " + c["metric"])
            ok = value >= c["threshold"] if c["operator"] == ">=" else value <= c["threshold"]
            if not ok:
                issues.append(
                    f"Failed criterion {endpoint['id']}.{c['metric']}: {value:.6f} {c['operator']} {c['threshold']}"
                )
    if plan.get("failure_reviews") and not any(
        c["metric"] == "delta_auc" and c["operator"] == ">=" and c["threshold"] > 0
        for c in declared["criteria"]
    ):
        issues.append("A previously failed method needs a matched-baseline improvement criterion")
    return results, issues


def assess(root, registry=None):
    """Report performance and an improvement plan independently of result availability."""
    if registry is None:
        registry = DEFAULT_REGISTRY
    root = Path(root)
    decision = check(root, registry, for_execution=False)
    frozen = read(root / "method_plan.frozen.json")
    plan = frozen["plan"]
    limitations = [f"{e['id']}: {e['limitation']}" for e in plan["endpoints"] if text(e.get("limitation"))]
    scale = plan["scale"]
    low, high = scale.get("validated_min_mpp"), scale.get("validated_max_mpp")
    if all(isinstance(v, list) and len(v) == 2 and all(number(x) and x > 0 for x in v) for v in (low, high)):
        if any(not lo <= value <= hi for lo, value, hi in zip(low, scale["model_mpp"], high)):
            limitations.append("Model input is outside the declared evaluation scale")
    else:
        limitations.append("The evaluated input scale is not documented")
    for endpoint in plan["endpoints"]:
        if not endpoint["supported"]:
            continue
        try:
            receipt(root, endpoint.get("compatibility_evidence"))
        except GateError as e:
            limitations.append(f"{endpoint['id']}: {e}")
    manifest_path = root / "pathology_manifest.json"
    if manifest_path.is_file():
        manifest = read(manifest_path)
        route = manifest.get("routing", {})
        if route.get("compatible") is False or route.get("decision") == "available_model":
            limitations.append(route.get("limitations") or "The chosen model has limited validation")
        missing = set(route.get("target_labels", [])) - set(route.get("actual_output_labels", []))
        if missing:
            limitations.append("Labels outside the model output: " + ", ".join(sorted(missing)))
        review = manifest.get("overlay_review") or {}
        overlay_sha = manifest.get("artifact_sha256", {}).get("overlay")
        if review and overlay_sha and review.get("overlay_sha256") != overlay_sha:
            limitations.append("The overlay review describes a different output")
        elif not manifest.get("quality_checks", {}).get("overlay_qc_passed"):
            limitations.append(review.get("notes") or "Prediction and overlay quality review is pending")
    reviews = plan.get("failure_reviews") or []
    reviews = [review for review in reviews if isinstance(review, dict)] if isinstance(reviews, list) else []
    relevant = [r for r in history(registry) if r["task_family"] == plan["task_family"]]
    unreviewed = [
        r
        for r in relevant
        if not any(
            review.get("failure_id") == r["failure_id"] or review.get("failure_token") == review_token(r)
            for review in reviews
        )
    ]
    if unreviewed:
        limitations.append(f"{len(unreviewed)} related failure(s) need review")
    steps = [
        review["change"] + " Then test: " + review["test"]
        for review in reviews
        if text(review.get("change")) and text(review.get("test"))
    ]
    record = root / "method_evaluation.json"
    results = {}
    if not record.is_file():
        status = "NOT_EVALUATED"
        limitations.append("No independent evaluation is recorded")
        steps.append(
            "Collect reference labels, set the operating rule on patient-disjoint calibration data, and evaluate frozen predictions on a separate test cohort."
        )
    else:
        try:
            results, issues = evaluate(root, frozen)
            limitations.extend(issues)
            status = "NEEDS_IMPROVEMENT" if limitations else "MEETS_TARGETS"
            if issues:
                steps.append(
                    "Investigate the missed criteria, compare a targeted change against the frozen baseline on matching cases, and test the selected method on untouched patients."
                )
        except (GateError, KeyError, TypeError, ValueError, AttributeError) as exc:
            limitations.append(str(exc))
            status = "INSUFFICIENT_EVIDENCE"
            steps.append(
                "Correct the evaluation evidence and repeat the independent check with frozen weights and cutoffs."
            )
    if unreviewed:
        steps.append("Review the related failure records and use them to select the next bounded comparison.")
    if limitations and not steps:
        steps.append("Address the recorded limitations and verify the change on a held-out cohort.")
    return {
        "status": status,
        "plan_sha256": decision["plan_sha256"],
        "metrics": results,
        "limitations": limitations,
        "next_steps": steps,
    }


def improvement_summary(root, registry=None):
    """Keep optional assessment problems out of the result-serving path."""
    try:
        return assess(root, registry)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        return {
            "status": "INSUFFICIENT_EVIDENCE",
            "metrics": {},
            "limitations": [str(exc)],
            "next_steps": ["Correct the assessment records and rerun the improvement assessment."],
        }
