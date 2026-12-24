"""Render and verify spatial decision overlays and region proposal evidence."""
import math
from pathlib import Path

from pathology_method_gate import filehash, need, number, read, receipt, require_task_intake, text, verify_result

CUTOFF = 0.875
PLAIN_RECORD = "region_proposal_plain.json"
FULL_RECORD = "region_proposal_full.json"
MASK_OVERLAY = "mask_overlay"


def positive_pair(values):
    return isinstance(values, list) and len(values) == 2 and all(
        number(value) and value > 0 for value in values
    )


def rectangle(bounds):
    return (isinstance(bounds, list) and len(bounds) == 4
            and all(type(value) is int for value in bounds)
            and bounds[0] < bounds[2] and bounds[1] < bounds[3])


def contains(outer, inner):
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and outer[2] >= inner[2] and outer[3] >= inner[3])


def validate_plan(plan, full_required):
    raster = plan.get("region_proposal")
    need(isinstance(raster, dict), "Freeze a region_proposal plan before running a region proposal")
    need("visualization" not in raster or raster["visualization"] == MASK_OVERLAY,
         "Region proposal visualization must be mask_overlay")
    bounds, size = raster.get("bounds_level0"), raster.get("size")
    need(rectangle(bounds) and min(bounds[:2]) >= 0, "Region proposal needs level-0 raster bounds")
    need(positive_pair(size) and all(type(value) is int for value in size)
         and positive_pair(raster.get("mpp")), "Region proposal needs raster size and physical scale")
    score_method = raster.get("score_method", "legacy_rank")
    need(score_method in ("model_score", "legacy_rank"), "Unknown region proposal score method")
    if score_method == "model_score":
        cutoff = raster.get("cutoff")
        review_cutoff = raster.get("review_cutoff", cutoff)
        need(number(cutoff) and 0 <= cutoff <= 1,
             "Model-score region proposals need a frozen cutoff in [0, 1]")
        need(number(review_cutoff) and 0 <= review_cutoff <= cutoff,
             "Review cutoff must be in [0, cutoff]")
    if full_required:
        review_mpp = raster.get("review_mpp")
        need(positive_pair(review_mpp) and all(a < b for a, b in zip(review_mpp, raster["mpp"]))
             and text(raster.get("review_image_route")),
             "Full Harness needs a finer review scale and a retained-image viewing route before inference")
        if "survey_mpp" in raster:
            survey_mpp = raster["survey_mpp"]
            need(positive_pair(survey_mpp) and all(a >= b for a, b in zip(survey_mpp, review_mpp)),
                 "Full Harness survey sampling must be at least as coarse as detail review sampling")
    return raster


def rank_scores(scores, executed):
    import numpy as np

    ranks = np.zeros(scores.shape)
    values = scores[executed]
    if values.size:
        _, groups, counts = np.unique(values, return_inverse=True, return_counts=True)
        ranks[executed] = ((counts.cumsum() - (counts - 1) / 2) / values.size)[groups]
    return ranks


def proposal_scores(original, shifted, original_executed, shifted_executed, mpp):
    import numpy as np
    from scipy.ndimage import gaussian_filter

    support = original_executed | shifted_executed
    dual = original_executed & shifted_executed
    original_rank = rank_scores(original, original_executed)
    shifted_rank = rank_scores(shifted, shifted_executed)
    blend = original_rank + shifted_rank
    blend[dual] = 0.15 * original_rank[dual] + 0.85 * shifted_rank[dual]
    contextual = np.zeros(blend.shape)
    for width_um in (50, 200):
        sigma = (width_um / mpp[1], width_um / mpp[0])
        weights = gaussian_filter(support.astype(float), sigma, mode="constant")
        values = gaussian_filter(blend, sigma, mode="constant")
        contextual[support] += 0.5 * values[support] / weights[support]
    plain_mask = support & (contextual >= CUTOFF)
    recovery = dual & (contextual >= 0.70) & (contextual < CUTOFF) & (blend >= CUTOFF)
    if recovery.any():
        recovery &= original >= np.quantile(original[original_executed], .90, method="linear")
        recovery &= shifted >= np.quantile(shifted[shifted_executed], .90, method="linear")
    return support, blend, contextual, plain_mask, recovery


def model_scores(original, shifted, original_executed, shifted_executed, cutoff, review_cutoff=None):
    """Combine aligned model scores without changing their absolute scale."""
    import numpy as np

    review_cutoff = cutoff if review_cutoff is None else review_cutoff
    need(number(cutoff) and number(review_cutoff) and 0 <= review_cutoff <= cutoff <= 1,
         "Invalid model-score proposal or review cutoff")
    for scores, executed in ((original, original_executed), (shifted, shifted_executed)):
        values = scores[executed]
        need(np.isfinite(values).all() and ((values >= 0) & (values <= 1)).all(),
             "Executed model scores must be finite and in [0, 1]")
    support = original_executed | shifted_executed
    dual = original_executed & shifted_executed
    blend = np.zeros(original.shape, dtype=float)
    blend[original_executed] = original[original_executed]
    blend[shifted_executed] += shifted[shifted_executed]
    blend[dual] *= 0.5
    mask = support & (blend >= cutoff)
    recovery = support & ~mask & (blend >= review_cutoff)
    return support, blend, blend.copy(), mask, recovery


def render_heatmap(unmarked, scores, visible):
    import numpy as np

    # HSV at full saturation/value, with hue 240 degrees times (1 - score).
    hue = 4 * (1 - np.clip(scores[visible], 0, 1))
    midpoint = 1 - np.abs(hue % 2 - 1)
    sector = np.minimum(hue.astype(int), 4)
    colors = np.column_stack((
        np.where(sector == 0, 1, np.where((sector == 1) | (sector == 4), midpoint, 0)),
        np.where((sector == 1) | (sector == 2), 1, np.where((sector == 0) | (sector == 3), midpoint, 0)),
        np.where(sector >= 3, 1, np.where(sector == 2, midpoint, 0)),
    ))
    output = unmarked.copy()
    output[visible] = np.rint(0.38 * unmarked[visible] + 0.62 * 255 * colors).astype(np.uint8)
    return output


def render_mask_overlay(unmarked, mask):
    """Fill proposed pixels with 40% red over the aligned RGB source."""
    import numpy as np

    output = unmarked.copy()
    output[mask] = np.rint(0.60 * unmarked[mask] + 0.40 * np.array([255, 0, 0])).astype(np.uint8)
    return output


def raster_array(bundle, key, shape, *, mask=False):
    import numpy as np

    need(key in bundle, f"Missing region proposal raster: {key}")
    value = bundle[key]
    need(value.shape == shape and (value.dtype == bool if mask else value.dtype.kind == "f"),
         f"Invalid shape or data type for region proposal raster: {key}")
    return value


def check_scores(actual, expected, name):
    import numpy as np

    need(np.allclose(actual, expected, rtol=0, atol=1e-7), f"Incorrect {name} scores")


def read_rgb(path, image_format, size=None, *, opaque=False):
    import numpy as np
    from PIL import Image

    with Image.open(path) as image:
        need(image.format == image_format and (size is None or image.size == tuple(size)),
             f"Invalid format or raster size for {path.name}")
        if opaque:
            need(image.mode == "RGB" and "transparency" not in image.info and image.n_frames == 1,
                 "Mask overlay must be a static, opaque RGB PNG")
        return np.asarray(image.convert("RGB"))


def verify_images(root, record, unmarked, scores, visible, mask, output_key):
    import numpy as np

    size = mask.shape[::-1]
    mask_image = read_rgb(receipt(root, record.get("mask")), "PNG", size)
    need(np.all(mask_image == (255 * mask)[..., None]), "Proposal PNG does not match its threshold mask")
    overlay = output_key == "overlay"
    if overlay:
        need("heatmap" not in record, "Mask overlay records must omit heatmaps")
    need(output_key in record, f"Region proposal record is missing its {output_key} reference")
    path = receipt(root, record[output_key])
    image = read_rgb(path, "PNG", size, opaque=overlay)
    if overlay:
        need(np.array_equal(image, render_mask_overlay(unmarked, mask)),
             "Overlay pixels differ from the final mask composited over the aligned source")
    else:
        need(np.array_equal(image, render_heatmap(unmarked, scores, visible)),
             "Heatmap pixels differ from the specified score colors or execution coverage")
    return path


def verify_review_capture(root, field, image_path, raster, slide_sha):
    from pathology_memory import verify_receipt

    capture_path = receipt(root, field.get("memory"))
    capture = verify_receipt(capture_path, slide_sha)
    need(image_path == (capture_path.parent / capture["input_file"]).resolve()
         and field["mpp"] == capture["output_mpp"], "Review PNG must be the verified retained-memory export")
    x, y, w, h = capture["bounds_level0"]
    captured = [x, y, x + w, y + h]
    bounds, size = raster["bounds_level0"], raster["size"]
    step = [(bounds[i + 2] - bounds[i]) / size[i] for i in range(2)]
    need(all(math.isclose(step[i] * capture["source_mpp"][i], raster["mpp"][i], rel_tol=1e-6)
             for i in range(2)), "Review capture and raster physical scales disagree")
    for i in range(2):
        lo, hi = field["core_px"][i], field["core_px"][i + 2]
        need(captured[i] <= bounds[i] + lo * step[i] + 1e-6
             and captured[i + 2] >= bounds[i] + hi * step[i] - 1e-6,
             "The retained review image does not cover its declared core")
    need(all(abs(captured[i] - (bounds[i % 2] + pixel * step[i % 2])) <= step[i % 2]
             for i, pixel in enumerate(field["context_px"])), "Review context is displaced from its memory receipt")


def review_coverage(root, record, raster, slide_sha=None):
    import numpy as np
    from PIL import Image

    fields = record.get("fields")
    need(isinstance(fields, list), "Full Harness needs a reviewed-field record")
    width, height = raster["size"]
    mpp, review_mpp = raster["mpp"], raster["review_mpp"]
    survey_mpp = raster.get("survey_mpp")
    covered = np.zeros((height, width), dtype=bool)
    detailed = covered.copy() if survey_mpp is not None else covered
    trims, additions = covered.copy(), covered.copy()
    for field in fields:
        need(isinstance(field, dict), "Invalid Full Harness review field")
        core, context, sampling = field.get("core_px"), field.get("context_px"), field.get("mpp")
        need(rectangle(core) and contains([0, 0, width, height], core)
             and rectangle(context) and contains(context, core), "Invalid aligned review core or context")
        decision = field.get("decision")
        survey = decision == "survey"
        need(decision in ("survey", "keep", "unresolved", "trim", "add", "trim_and_add")
             and text(field.get("observation")), "Each reviewed field needs a decision and visual observation")
        need(not survey or survey_mpp is not None, "Survey fields require a frozen survey scale")
        limit = survey_mpp if survey else review_mpp
        need(positive_pair(sampling) and all(a <= b for a, b in zip(sampling, limit)),
             "Review imagery is coarser than the frozen review scale")
        path = receipt(root, field.get("image"))
        if slide_sha:
            verify_review_capture(root, field, path, raster, slide_sha)
        else:
            size_px = [round((context[i + 2] - context[i]) * mpp[i] / sampling[i]) for i in range(2)]
            with Image.open(path) as image:
                need(image.format == "PNG" and all(abs(a - b) <= 1 for a, b in zip(image.size, size_px)),
                     "Review image dimensions do not match recorded context and sampling")
                image.verify()
        x0, y0, x1, y1 = core
        covered[y0:y1, x0:x1] = True
        if not survey:
            detailed[y0:y1, x0:x1] = True
        if decision in ("trim", "trim_and_add"):
            trims[y0:y1, x0:x1] = True
        if decision in ("add", "trim_and_add"):
            additions[y0:y1, x0:x1] = True
    return covered, detailed, trims, additions


def verify(root, frozen, registry, arm):
    import numpy as np

    root = Path(root)
    full = arm == "full"
    raster = validate_plan(frozen["plan"], full)
    output_key = "overlay" if raster.get("visualization") == MASK_OVERLAY else "heatmap"
    direct_scores = raster.get("score_method") == "model_score"
    size, mpp = raster["size"], raster["mpp"]
    shape = tuple(reversed(size))
    baseline_path = root / PLAIN_RECORD
    baseline = read(baseline_path)
    need(isinstance(baseline, dict) and baseline.get("schema_version") == 1
         and baseline.get("plan_sha256") == frozen["plan_sha256"],
         "Model-Only region proposal must bind the frozen method plan")
    worker_ref = baseline.get("worker")
    verify_result(root, baseline.get("result"), worker_ref, registry)
    worker_path = receipt(root, worker_ref)
    raw_path = receipt(root, baseline.get("grids"))
    need(raw_path.is_relative_to(worker_path.parent)
         and read(worker_path)["output_files"].get(raw_path.relative_to(worker_path.parent).as_posix()) == filehash(raw_path),
         "Raw region proposal grids must be verified model-worker outputs")
    with np.load(raw_path, allow_pickle=False) as grids:
        a = raster_array(grids, "original", shape)
        b = raster_array(grids, "shifted", shape)
        va = raster_array(grids, "original_executed", shape, mask=True)
        vb = raster_array(grids, "shifted_executed", shape, mask=True)
        need(np.isfinite(a[va]).all() and np.isfinite(b[vb]).all(), "Executed grid scores must be finite")
        if direct_scores:
            support, blend, scores, mask, recovery = model_scores(
                a, b, va, vb, raster["cutoff"], raster.get("review_cutoff"))
        else:
            support, blend, scores, mask, recovery = proposal_scores(a, b, va, vb, mpp)
    with np.load(receipt(root, baseline.get("layers")), allow_pickle=False) as layers:
        check_scores(raster_array(layers, "blend", shape), blend,
                     "model score blend" if direct_scores else "pre-smoothing blend")
        check_scores(raster_array(layers, "scores", shape), scores,
                     "Model-Only" if direct_scores else "Model-Only contextual")
    unmarked = read_rgb(receipt(root, baseline.get("unmarked")), "JPEG", size)
    baseline_image = verify_images(root, baseline, unmarked, scores, support, mask, output_key)
    outcome = {"status": "PLAIN_REGION_PROPOSAL_VERIFIED", "plan_sha256": frozen["plan_sha256"],
               "plain_sha256": filehash(baseline_path), "plain_pixels": int(mask.sum()),
               "recovery_candidates": int(recovery.sum())}
    if not full:
        if output_key == "overlay":
            outcome["overlay"] = baseline["overlay"]
        return outcome

    full_path = root / FULL_RECORD
    reviewed = read(full_path)
    need(isinstance(reviewed, dict) and reviewed.get("schema_version") == 1
         and receipt(root, reviewed.get("baseline")) == baseline_path.resolve(),
         "Full Harness must bind the exact frozen Model-Only region proposal")
    routed = require_task_intake(frozen["plan"], root)
    slide_sha = routed["source_digest"] if routed["source_kind"] == "virtual_slide" else None
    covered, detailed, trims, additions = review_coverage(root, reviewed, raster, slide_sha)
    if "survey_mpp" in raster:
        uncovered = covered.size - int(covered.sum())
        need(uncovered == 0, f"Full Harness review incomplete: {uncovered} requested pixels unsurveyed")
        eligible_additions = recovery if direct_scores else support & ~mask & (blend >= CUTOFF)
    else:
        uncovered_baseline, uncovered_recovery = int((mask & ~covered).sum()), int((recovery & ~covered).sum())
        need(not (uncovered_baseline or uncovered_recovery),
             f"Full Harness review incomplete: {uncovered_baseline} proposed and {uncovered_recovery} recovery pixels unreviewed")
        eligible_additions = recovery
    with np.load(receipt(root, reviewed.get("layers")), allow_pickle=False) as layers:
        excluded = raster_array(layers, "excluded", shape, mask=True)
        added = raster_array(layers, "added", shape, mask=True)
        need(not (excluded & ~(mask & trims)).any(), "Trims need a proposed pixel and a reviewed trim decision")
        need(not (added & ~(eligible_additions & additions)).any(),
             "Additions need model-supported pixels and a reviewed add decision")
        reviewed_scores = scores.copy()
        reviewed_scores[added] = blend[added]
        check_scores(raster_array(layers, "scores", shape), reviewed_scores, "Full Harness")
    reviewed_image = verify_images(root, reviewed, unmarked, reviewed_scores,
                                   support & ~excluded, (mask & ~excluded) | added, output_key)
    description = "mask overlay" if output_key == "overlay" else "continuous heatmap"
    need(reviewed_image != baseline_image, f"Full Harness requires a separate {description} file")
    if output_key == "overlay":
        outcome["overlay"] = reviewed["overlay"]
    return {**outcome, "status": "FULL_REGION_PROPOSAL_VERIFIED", "full_sha256": filehash(full_path),
            "reviewed_pixels": int(covered.sum()), "detail_reviewed_pixels": int(detailed.sum()),
            "reviewed_fields": len(reviewed["fields"]), "excluded_pixels": int(excluded.sum()),
            "added_pixels": int(added.sum()), "added_outside_recovery_pixels": int((added & ~recovery).sum())}
