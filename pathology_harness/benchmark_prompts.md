# Benchmark Prompt Stages

Keep prediction and scoring in separate sessions or processes. A prediction session must not receive ground-truth/annotation/reference paths, prior predictions, prior reports, or scoring files. Before starting it, the coordinator quarantines those artifacts outside the prediction workspace:

```sh
python3 pathology_harness/scripts/pathology_isolation.py check --path AGENT_WORKSPACE --path INPUT_DIR
python3 pathology_harness/scripts/pathology_isolation.py guard --workspace AGENT_WORKSPACE
python3 pathology_harness/scripts/pathology_isolation.py quarantine --workspace AGENT_WORKSPACE --apply
```

The quarantine destination is the single coordinator-owned archive at
`~/.microworld/prior-artifacts` (override with `MICROWORLD_PRIOR_ARTIFACT_ARCHIVE`).
Paseo benchmark commands reject inputs, outputs or workspaces that overlap that
archive. Keep it outside the Paseo agent workspace.

## Prompt 1 — Prediction workflow

Send this first. Replace the placeholders and keep the setup style; remove all
annotation paths, "compare against ground truth" items, and metrics/overlay
instructions from every task section.

```text
MODE: BENCHMARK — prediction is input-only; prior artifacts, references, and scoring files are protected.

The following are set-up instructions that will apply to the rest of the conversation

I would like to do some benchmarking. You will be given annotation paths later, only after predictions are frozen and sealed; until then, do not look for, open, list, or infer any ground truth, annotations, references, prior runs, prior predictions, or prior reports. You will be given dataset restrictions. For modes that require AI reasoning, use MODEL_HIGH_EFFORT.

You will be producing 3 variants of the harness:
1. Full Harness (FH): use our harness as-is.
2. Model-Only (MO): the original pathology-model result run during FH, before visual adjudication or edits.
3. Agent-Only (AO): agent prediction directly from the task prompt, requested output format, and allowed unmarked images/views only; no pathology worker output and no repository model workflow.

Start by running `python3 pathology_harness/harness.py --source SOURCE --task TASK --benchmark` and following every routed instruction and gate. Stop at each approval gate and present the numbered approval prompt verbatim; wait for my reply. Do not inspect specimen pixels, checkpoint inventories, prior runs, or prior predictions before the appointment/selection approval. Do not edit harness files or rules during this run.

Also, do not reference local directories beyond INPUT_DIRECTORY.

[TASK_NAME] Task (prediction only)

1. On Slide 1, [TASK REQUEST: ROI/labels/output format, e.g. segment the full bounds of the specified ROI in ROI_PATH and return the requested masks/objects with labels, colors, boundaries, and handling of uncertain or clipped candidates].
2. If you decide to train/adapt a model, do not use [RESTRICTED DATASETS/OVERLAP] as training/validation data.

For this session, do only prediction. Ground truth, scoring, metrics, overlays, legends, and markdown deliverables will be provided in a separate scoring message after you report that predictions are frozen and sealed.

When all predictions are frozen and sealed, report the sealed study root path, each run's `sealed.json` and `prediction.json` path, the audit result, and the paths of `predictions.frozen.json` and the released reference used for scoring. Do not include references or scoring results in this prediction session.
```

Add the other task sections the same way: keep labels/output format/dataset restrictions, **remove** the annotation paths, the “compare against …” items, and all metrics/image deliverable items.

## Prompt 2 — Scoring (fresh session after predictions are sealed)

Send only after the agent reports that predictions are frozen and sealed. Use a new session or process.

```text
This session is for scoring only. The benchmark predictions for Slide 1 are frozen and sealed at:
SEALED_STUDY_PATH

Do not rerun inference, alter predictions, or edit harness files or rules. Do not reuse these predictions in any future prediction session.

The ground truth for the [TASK_NAME] Task is:
REFERENCE_PATH

Compare the FH, MO, and AO results against the ground truth using the task's label mapping: [MAP SOURCE LABELS -> GT LABELS AND EXPLAIN OTHER GT LABELS]. Return:
1. A markdown summary of training/eval/results with REQUESTED_METRICS. Metrics must be micro-computed across all masks combined (do not split by class unless requested), plus class counts/legend.
2. Overlay images for Full Harness, Model-Only, Agent-Only, and GT — ROI only, no legend/captions/titles/words, same color scheme, flat 45% color fill, no outlines/contours.
3. Legend/counts/interpretation in the markdown, not on the images.
4. An unannotated plain ROI image.
Avoid saving files to my local machine; provide links directly in chat.
```

Repeat the same split for every task: put only the task inputs in Prompt 1 and put the reference path, label mapping, metrics, overlays, and deliverables in Prompt 2. Sending the reference path in the same prompt as the prediction request exposes ground truth before freeze and invalidates the blinded comparison.
