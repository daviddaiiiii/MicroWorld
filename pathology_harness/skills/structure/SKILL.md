---
name: structure
description: Anatomical structures, tissue compartments and spatial regions within fields or slides.
---

# Structure Tasks

A structure is a spatial unit such as a gland, duct, vessel, glomerulus or tissue compartment. Define whether the endpoint concerns individual objects, contiguous tissue, a boundary or a relationship between structures. Match organ, stain, sampling, physical context and trained checkpoint to each requested label. Check that the annotations and field of view represent both sides of any boundary used to infer containment, adjacency or crossing.

- **Classification** returns the structure or region identifier, its source location, supported class or abstention, score meaning and evidence coverage.
- **Segmentation** returns registered class masks or separate instance IDs as requested, with a label key, source transform, valid area and overlay. Document treatment of interiors, holes, overlaps, ignored areas and incomplete structures. Report physical area or counts with units and denominator when requested.

Review class and geometry separately against aligned imagery. Check continuity across fields, missing context, artifacts, disconnected fragments and boundary ambiguity. Retain the original prediction and log each supported change and unresolved area. Recompute affected summaries. Use the declared comparison criteria for boundary, instance or overlap quality.

For region proposals, use the WSI skill's spatial review guidance and the region verifier even when the requested extent is a single ROI.
