---
name: cell
description: Individual nuclei or cells, their identities, locations, boundaries and counts.
---

# Cell and Nuclear Tasks

The unit is one biological object, even in a whole-slide census. Establish whether the requested outline is a nucleus, cytoplasm or entire cell. A nucleus can support a cell proxy only when the training labels and requested interpretation agree. Define the countable area, the rule for objects crossing its border and the handling of overlapping fields.

Match organ, stain, physical sampling on both axes and surrounding context to the checkpoint's trained head. Map each requested phenotype to its actual training and validation labels. Check pooled classes, rare cells, debris and crowded objects. Keep unknown or ambiguous objects explicit.

- **Classification** returns a stable object ID, source position, supported type or abstention, and the model's score with its meaning. Report counts or densities with the denominator, units and excluded objects when requested.
- **Segmentation** returns aligned instance IDs with masks or contours, centroids, and a type table when requested. Preserve the source transform and valid area. Resolve duplicates across tiles with a declared rule. Supply a registered overlay.

Review the aligned capture and prediction together at the model's physical scale. Check splits, merges, truncation, omitted nuclei and phenotype assignments independently. Record locations and evidence for changes, retain the original output and recompute affected measurements. Compare detection and typing separately when reference evidence is available.
