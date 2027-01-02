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

For direct-dataset PUMA runs, expose only the prediction-safe staging root
`/mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe` during
prediction. Its `training`, `evaluation/inputs`, and `runs` directories are the
only dataset paths the prediction session receives. The scoring reference lives
separately under
`/mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/scoring/reference` and
is released only after predictions are frozen and sealed. The public PUMA
release has no official public evaluation split, so `fold_0` is a documented
image-level 80/20 split of the 206 public ROIs stratified by specimen type
(`split_manifest.json`, seed 42).

## Prompt 1 — Prediction workflow

Send this first. Replace the placeholders and keep the setup style; remove all
annotation paths, "compare against ground truth" items, and metrics/overlay
instructions from every task section.

```text
MODE: BENCHMARK — prediction is input-only; prior artifacts, references, and scoring files are protected.

The following are set-up instructions that will apply to the rest of the conversation.

I would like to do some benchmarking on the PUMA dataset. The prediction-safe dataset for this session is mounted at:

- Training fold: /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe/training
- Evaluation crop images only: /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe/evaluation/inputs
- Writable run output: /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe/runs

Evaluation annotations, reference masks, prior runs, prior predictions, and prior reports are not available in this session. They will be released only after predictions are frozen and sealed. Until then, do not look for, open, list, infer, or use any evaluation annotations, reference masks, ground truth, prior runs, prior predictions, or prior reports. Do not inspect any dataset directory outside the three roots above; the harness repository and its own runtime files are allowed. You will be given dataset restrictions. For modes that require AI reasoning, use MODEL_HIGH_EFFORT.

You will be producing 3 variants of the harness:

1. Full Harness (FH): use our harness as-is.
2. Model-Only (MO): the original pathology-model result run during FH, before visual adjudication or edits.
3. Agent-Only (AO): agent prediction directly from the task prompt, requested output format, and allowed unmarked evaluation crop images only; no pathology worker output and no repository model workflow.

Start by running `python3 pathology_harness/harness.py --source physical --task TASK --benchmark` and following every routed instruction and gate. Stop at each approval gate and present the numbered approval prompt verbatim; wait for my reply. Do not inspect specimen pixels, checkpoint inventories, prior runs, or prior predictions before the appointment/selection approval. Do not edit harness files or rules during this run.

[PUMA TASK_NAME] Task (prediction only)

1. Use the PUMA training fold at /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe/training for any permitted training, adaptation, validation, thresholding, or model selection. Use only the training fold for those purposes.
2. Do not use PUMA evaluation crop images or evaluation labels for training, validation, thresholding, checkpoint selection, adaptation, or prompt design. Evaluation crops are for inference only.
3. Run prediction on the evaluation crop images in /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe/evaluation/inputs and produce predictions for FH, MO, and AO in the requested output format: [TASK REQUEST: ROI/crop scope, labels, and output format, e.g. nuclear instance masks with labels/classes and requested boundaries or handling of uncertain/clipped instances].
4. Write all predictions and benchmark artifacts under /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/prediction_safe/runs.
5. If you decide to train/adapt a model, do not use [RESTRICTED DATASETS/OVERLAP] as training/validation data. In particular, never train or tune on PUMA evaluation labels.

Do not score, compute metrics, inspect reference masks, generate GT comparisons, or produce overlays/legends/markdown evaluation deliverables in this session. These will be done in a separate scoring session after you report that predictions are frozen and sealed.

When all predictions are frozen and sealed, report the sealed study root path, each run's `sealed.json` and `prediction.json` path, the audit result, and the paths of `predictions.frozen.json`. Do not include references or scoring results in this prediction session.
```

Add the other task sections the same way: keep labels/output format/dataset restrictions, **remove** the annotation paths, the “compare against …” items, and all metrics/image deliverable items.

## Prompt 2 — Scoring (fresh session after predictions are sealed)

Send only after the agent reports that predictions are frozen and sealed. Use a new session or process.

```text
This session is for scoring only. The PUMA benchmark predictions for FH, MO, and AO are frozen and sealed at:
SEALED_STUDY_PATH

The PUMA evaluation annotations/reference for scoring are now released at:
/mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/scoring/reference

Do not rerun inference, alter predictions, retrain or tune models, or edit harness files or rules. Do not reuse these predictions in any future prediction session.

The reference contains:
- /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/scoring/reference/annotations/nuclei_instances
- /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/scoring/reference/annotations/nuclei_classes
- /mnt/weimin/daigaole/iris/dataset/PUMA/benchmark/fold_0/scoring/reference/annotations/tissue_classes

Compare the FH, MO, and AO results against the PUMA evaluation annotations using the task's label mapping: [MAP SOURCE LABELS -> GT LABELS AND EXPLAIN OTHER GT LABELS]. Return:
1. A markdown summary of training/eval/results with REQUESTED_METRICS. Metrics must be micro-computed across all masks combined (do not split by class unless requested), plus class counts/legend.
2. Overlay images for Full Harness, Model-Only, Agent-Only, and GT — ROI/crop only, no legend/captions/titles/words, same color scheme, flat 45% color fill, no outlines/contours.
3. Legend/counts/interpretation in the markdown, not on the images.
4. Unannotated plain evaluation crop images.
5. The exact scoring inputs used and the sealed study path so the results are traceable.
Avoid saving files to my local machine; provide links directly in chat.
```

Repeat the same split for every task: put only the task inputs in Prompt 1 and put the reference path, label mapping, metrics, overlays, and deliverables in Prompt 2. Sending the reference path in the same prompt as the prediction request exposes ground truth before freeze and invalidates the blinded comparison.
