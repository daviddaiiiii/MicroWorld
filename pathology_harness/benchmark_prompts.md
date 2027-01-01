# Benchmark Prompt Stages

Keep prediction and scoring in separate sessions or processes. A prediction
session must not receive ground-truth/annotation/reference paths, prior
predictions, prior reports, or scoring files. Before starting it, the
coordinator quarantines those artifacts outside the prediction workspace:

```sh
python3 pathology_harness/scripts/pathology_isolation.py check --path AGENT_WORKSPACE --path INPUT_DIR
python3 pathology_harness/scripts/pathology_isolation.py guard --workspace AGENT_WORKSPACE
python3 pathology_harness/scripts/pathology_isolation.py quarantine --workspace AGENT_WORKSPACE --apply
```

The quarantine destination is the single coordinator-owned archive at
`~/.microworld/prior-artifacts` (override with `MICROWORLD_PRIOR_ARTIFACT_ARCHIVE`).
Paseo benchmark commands reject inputs, outputs or workspaces that overlap that
archive. Keep it outside the Paseo agent workspace.

## Prompt 1 — Prediction workflow (send to the agent)

> MODE: BENCHMARK — prediction is input-only; prior artifacts, references, and scoring files are protected.
>
> Run the MicroWorld harness for this benchmark request:
> `python3 pathology_harness/harness.py --source virtual_slide --task structure --benchmark`.
> Read every routed file and follow it exactly. The source slide is `SLIDE`,
> the ROI is `ROI`, and the requested labels are `LABELS`.
> Complete task intake and the independent method selection, then stop at
> `WAITING_SELECTION_APPROVAL` and present the approval request verbatim.
> Do not inspect specimen pixels, checkpoint inventories, caches, prior runs,
> prior predictions, prior reports, annotations, references or ground truth
> before that approval. Do not edit harness files or rules during this run.
> After each approval, continue only to the next harness gate and stop when a
> gate is pending. Use the registered server and isolated worker for model
> execution; if a required resource is unavailable, report the blocker and stop.
> Finish only when all benchmark predictions are frozen and sealed. Do not score,
> do not look for ground truth or references, and do not modify sealed outputs.

## Prompt 2 — Scoring (fresh session after predictions are sealed)

> The benchmark predictions are frozen and sealed at `SEALED_STUDY_PATH`.
> The reference/ground-truth file is `REFERENCE_PATH`; this session is for
> scoring only. Do not rerun inference, alter predictions, or edit harness
> files. Compute the requested overall metrics from the sealed predictions and
> the reference, render the requested overlays, and report the metric table,
> class counts/legend and interpretation. Keep the reference and scores out of
> any future prediction session.

For ease of prompting, send Prompt 1 first. Once the agent reports sealed
predictions, send Prompt 2 in a new session. Sending the reference path in the
same prompt as the prediction request exposes ground truth before freeze and
invalidates the blinded comparison.
