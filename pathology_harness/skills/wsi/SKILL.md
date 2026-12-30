---
name: wsi
description: Whole-slide decisions, slide-wide spatial prediction and region proposals.
---

# Whole-Slide Tasks

A whole-slide decision combines evidence across tissue. Distinguish a slide label from a spatial output. Establish organ, stain, native sampling and physical field of view. Match the feature extractor, task head, checkpoint, aggregation and validation to each requested endpoint. Record the executed tissue coverage, sampling design, exclusions, missing areas and the rule for handling focal findings.

- **Classification** returns the slide ID, supported label or abstention, score and its interpretation, decision rule, coverage and uncertainty. Preserve tile coordinates, feature provenance and aggregation. Verify tile-bag evidence with pathology_wsi.py. Review relevant fields and compare focal evidence with the slide-wide context.
- **Segmentation or localization** returns a registered map with the class key, resolution, origin, valid support, declared cutoff and aligned overlay. Separate spatial class scores, attention or ranking, and coverage. A slide-level contribution alone cannot establish a lesion boundary.

## Spatial review

For a region proposal freeze the raster bounds, size, MPP, scoring rule, cutoffs, survey and finer review sampling, and retained-image route before inference. Keep both executed grids, score layers, support, mask, unmarked image, heatmap and overlay. Mark unobserved areas explicitly. Inspect the required survey, proposed and recovery areas at the declared scales. Preserve the original result and record each reviewed field's capture, alignment and decision. Use the verified worker output for disease-directed locations. Report gaps as incomplete coverage.

Run `python3 pathology_harness/scripts/pathology_method_gate.py verify-region-proposal --run-dir RUN` and retain the verification record. Bind a blinded review to its sealed response. For absence claims require a validated rule and adequate coverage of the relevant tissue.
