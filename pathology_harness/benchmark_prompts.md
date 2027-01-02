# Benchmark Prompt Stages

Keep prediction and scoring in separate sessions or processes, and give each
prediction mode its own fresh session where it needs model reasoning:

- **Session A (Full Harness + Model-Only):** run the approved worker and visual
  review through the harness. Full Harness (FH) is the final reviewed
  prediction; Model-Only (MO) is the original worker prediction from the same
  run, before review. MO does not get a separate agent session.
- **Session B (Agent-Only):** a completely fresh session that receives only the
  task prompt, output format, and allowed unmarked images/views. It must not see
  Session A, any worker output, FH/MO predictions, or the repository model
  workflow.
- **Session C (Scoring):** a fresh session opened only after every prediction is
  frozen and sealed. It receives the sealed study and the released reference.

A prediction session must not receive evaluation ground-truth/annotation/
reference paths, prior predictions, prior reports, or scoring files. Before
starting it, the coordinator quarantines those artifacts outside the prediction
workspace:

```sh
python3 pathology_harness/scripts/pathology_isolation.py check --path AGENT_WORKSPACE --path INPUT_DIR
python3 pathology_harness/scripts/pathology_isolation.py guard --workspace AGENT_WORKSPACE
python3 pathology_harness/scripts/pathology_isolation.py quarantine --workspace AGENT_WORKSPACE --apply
```

The quarantine destination is the single coordinator-owned archive at
`~/.microworld/prior-artifacts` (override with
`MICROWORLD_PRIOR_ARTIFACT_ARCHIVE`). Paseo benchmark commands reject inputs,
outputs or workspaces that overlap that archive. Keep it outside the Paseo agent
workspace.

For a benchmark study, declare harness runs in `runs` and worker-free
Agent-Only runs in `agent_runs`. Run the Agent-Only prediction with
`python3 pathology_harness/benchmark_sessions.py predict-agent --root STUDY
--run AO_RUN --inputs INPUT_DIR`. It sends no worker prediction. For FH/MO, run
the isolated worker and then `benchmark_sessions.py predict` as usual. The
sealed audit releases separate `full_harness`, `model_only` and `agent_only`
variants.

If an adapted checkpoint needs external encoder/config files, declare every
file as a hash-bound receipt in the frozen method plan's `inference_assets`
list (including the `inference_model`). The benchmark worker forwards exactly
those files and passes no arbitrary `--model-root`. Configure the stateless
prediction bridge with `pathology_harness/benchmark_bridge.py` on loopback,
`MICROWORLD_PREDICTION_PROTOCOL=chat_completions`,
`MICROWORLD_PREDICTION_ENDPOINT=http://127.0.0.1:PORT/v1/chat/completions`, and
`MICROWORLD_PREDICTION_PROVIDER` set to the selected Paseo provider. Create a
private coordinator-side config JSON with `host: "127.0.0.1"`, `port`, the
provider `upstream` URL, a `models` map such as
`{"tokenhub/deepseek-v4.1-flash-1214": "deepseek-v4.1-flash-1214"}`, a
`token_file` holding the provider credential, and a `client_token_file` holding
a separate coordinator token. Start the bridge with
`python3 pathology_harness/benchmark_bridge.py --config CONFIG` and set
`MICROWORLD_PREDICTION_TOKEN` to the client token. Keep both token files private
and outside the prediction workspace.

### Direct-dataset benchmarks

For a direct-dataset benchmark, Prompt 1A and Prompt 1B receive only the
prediction-safe training fold and the unmarked evaluation crop images under
`INPUT_DIRECTORY`, plus a writable `OUTPUT_DIRECTORY` for predictions. The
evaluation annotation directory is separate and denied until scoring; do not
place it under `INPUT_DIRECTORY`. Training-fold labels may be used only for a
harness-approved training or adaptation step, never as evaluation information.
Prompt 2 runs in a fresh session, receives the frozen and sealed predictions,
and only then receives the released evaluation annotations for scoring and
reporting.

## Prompt 1 — Prediction workflow

### Prompt 1A — Full Harness + Model-Only session

Send this first. Replace the placeholders and keep the setup style; remove all
annotation paths, "compare against ground truth" items, and metrics/overlay
instructions from every task section.

```text
MODE: BENCHMARK — prediction is input-only; prior artifacts, references, and scoring files are protected.

The following are set-up instructions that will apply to the rest of the conversation

I would like to do some benchmarking. You will be given annotation paths later, only after predictions are frozen and sealed; until then, do not look for, open, list, or infer any ground truth, annotations, references, prior runs, prior predictions, or prior reports. You will be given dataset restrictions. For modes that require AI reasoning, use MODEL_HIGH_EFFORT.

You will be producing the Full Harness (FH) and Model-Only (MO) variants for this case:
1. Full Harness (FH): use our harness as-is.
2. Model-Only (MO): the original pathology-model result run during FH, before visual adjudication or edits.

Agent-Only (AO) is produced in a separate fresh session and must not see this session's worker output, FH or MO predictions, or conversation. Do not produce AO here.

Start by running `python3 pathology_harness/harness.py --source SOURCE --task TASK --benchmark` and following every routed instruction and gate. Stop at each approval gate and present the numbered approval prompt verbatim; wait for my reply. Do not inspect specimen pixels, checkpoint inventories, prior runs, or prior predictions before the appointment/selection approval. Do not edit harness files or rules during this run.

Local paths: allowed paths are INPUT_DIRECTORY, OUTPUT_DIRECTORY, the harness repository, and your own runtime/temp files. Do not read, list, or search evaluation annotations or reference directories, the prior-artifact archive, prior runs/predictions/reports, other studies, or home configuration directories. Evaluation annotations may live in a separate directory; treat that directory as denied until the scoring session. Training-fold labels inside INPUT_DIRECTORY are allowed only for harness-approved training or adaptation.

[TASK_NAME] Task (prediction only)

1. On Slide 1, [TASK REQUEST: ROI/labels/output format, e.g. segment the full bounds of the specified ROI in ROI_PATH and return the requested masks/objects with labels, colors, boundaries, and handling of uncertain or clipped candidates].
2. If you decide to train/adapt a model, do not use [RESTRICTED DATASETS/OVERLAP] as training/validation data.

For this session, do only prediction. Ground truth, scoring, metrics, overlays, legends, and markdown deliverables will be provided in a separate scoring message after you report that predictions are frozen and sealed.

When all predictions are frozen and sealed, report the sealed study root path, each run's `sealed.json` and `prediction.json` path, and the audit result. Do not include references, released scoring paths, or scoring results in this prediction session; the coordinator will release them for the separate scoring session.
```

Add the other task sections the same way: keep labels/output format/dataset restrictions, **remove** the annotation paths, the “compare against …” items, and all metrics/image deliverable items.

### Prompt 1B — Agent-Only session (fresh session)

Open a fresh session after Prompt 1A has ended. Give it only the task prompt, output format, allowed unmarked images/views, and input directory. Do not include any worker output, FH/MO prediction, method run, prior conversation, or repository model workflow.

```text
MODE: BENCHMARK — Agent-Only prediction is input-only; prior artifacts, references, and scoring files are protected.

The following are set-up instructions that will apply to the rest of the conversation

I would like to do an Agent-Only (AO) benchmark prediction. You will be given annotation paths later, only after predictions are frozen and sealed; until then, do not look for, open, list, or infer any ground truth, annotations, references, prior runs, prior predictions, or prior reports. For modes that require AI reasoning, use MODEL_HIGH_EFFORT.

Do not run a pathology model worker, adapt or train a model, use the repository model workflow, or inspect any pathology checkpoint. Produce the AO prediction directly from the task prompt, the requested output format, and the allowed unmarked images/views only. Do not edit harness files or rules during this run.

Local paths: allowed paths are INPUT_DIRECTORY, OUTPUT_DIRECTORY, the harness repository, and your own runtime/temp files. Do not read, list, or search evaluation annotations or reference directories, the prior-artifact archive, prior runs/predictions/reports, other studies, or home configuration directories. Evaluation annotations may live in a separate directory; treat that directory as denied until the scoring session. Training-fold labels inside INPUT_DIRECTORY are allowed only for harness-approved training or adaptation.

[TASK_NAME] Task (prediction only)

1. On Slide 1, [TASK REQUEST: ROI/labels/output format, e.g. segment the full bounds of the specified ROI in ROI_PATH and return the requested masks/objects with labels, colors, boundaries, and handling of uncertain or clipped candidates].
2. Use only the allowed unmarked images/views in INPUT_DIRECTORY.

For this session, do only Agent-Only prediction. Ground truth, scoring, metrics, overlays, legends, and markdown deliverables will be provided in a separate scoring message after you report that predictions are frozen and sealed.

When the AO prediction is frozen and sealed, report the sealed study root path, the AO run's `sealed.json` and `prediction.json` path, and the audit result. Do not include references, released scoring paths, or scoring results in this prediction session; the coordinator will release them for the separate scoring session.
```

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

Repeat the same split for every task: put only the task inputs in Prediction sessions and put the reference path, label mapping, metrics, overlays, and deliverables in Prompt 2. Sending the reference path in the same prompt as the prediction request exposes ground truth before freeze and invalidates the blinded comparison.
