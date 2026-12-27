# Pathology Harness
This guide defines how Agent-Only (AO), Model-Only (MO), and Full Harness (FH) produce predictions and how to verify their evidence. Use `task.md` for the model inputs, review criteria, and deliverables for each endpoint.

## Harness Modes
**Agent-Only (AO).** The GPT agent makes the prediction directly from the task prompt, requested output format, and allowed unmarked images or views. It receives no pathology worker output and runs without the repository's model workflow. For a blinded benchmark, use a fresh isolated session per replicate. Freeze the same input package, starting views, and navigation budget across replicates. Keep reference annotations and earlier predictions with the coordinator.
**Model-Only (MO).** Run a compatible pathology model on the declared inputs with frozen inference settings and automatic postprocessing. Save and verify the model's original scores, masks, labels, or other outputs before visual adjudication or edits. Deliver that result on its own or use it as the exact frozen baseline for Full Harness.
**Full Harness (FH).** For structure segmentation, use the review instructions in `task.md#21-structural-classification-and-segmentation-instructions`. For other endpoints, start from the verified Model-Only baseline and review it against aligned specimen imagery. Apply the review rules for the requested endpoint. Preserve any baseline used and save the reviewed result and decision log separately. Full Harness includes review in benchmark runs. The reviewer can confirm a baseline as-is. For partial review, record the blocker and the unreviewed scope.

**Full Harness review timing.** Allow Full Harness review batches to finish and the result collector to wait for their outputs. Use a wall-clock cutoff only when the user specifies a time budget. Apply this to run-local scripts as well as shared launchers. If a batch fails or the agreed budget expires, record the affected fields and report any unreviewed coverage as partial.
**Model selection for Model-Only and Full Harness.** Choose only models listed in the model catalog `main.md#pathology-models-catalog`. This applies to the Model-Only baseline and any additional model used during Full Harness review. Use a compatible checkpoint or adapt a listed model with a task-specific head. Research eligible datasets as needed and follow the adaptation authorization workflow before downloading adaptation data or fitting. Follow the user’s dataset directions and record the source and version of the data used.
Use the relevant instructions for nuclear segmentation and typing (`task.md#11-nuclear-segmentation-and-typing`), structure-level tasks such as classification and segmentation (`task.md#2-structure-level-tasks`), or region proposals (`task.md#32-region-proposals-and-mask-overlays`).

**Review the frozen baseline**
1. **Route the requested output.** Follow the source workflow `../AGENTS.md#choose-source-workflow` and retained-capture rules `virtual_scanning.md#export-inputs--verify-provenance`. Match the endpoint, tissue, stain, model outputs, physical scale, and field of view. Carry user-supplied dataset directions in the task prompt. Declare the scope and outputs for both the baseline and review.
2. **Freeze the Model-Only baseline.** Retain verified model outputs, native labels and scores, and source images and coordinates. Review aligned imagery at the scale and context each decision requires.
3. **Keep supported outputs by default.** Use model scores and visual evidence together. Low scores, image artifacts, and ambiguity flag a closer look. Apply any review cutoff to the specific output and decision it covers. Keep the model's inference settings fixed.
4. **Refine outputs using specific visual evidence.** Record each change's location, the visible finding, and how it supports the change. Review geometry and class independently for spatial outputs. Refine a supported classification only when the imagery supports a more specific call. Review the supporting regions for measurements and aggregated outputs. Recompute affected values with the declared procedure if a revision changes their inputs. Additional specimen findings or locations require evidence from a declared compatible model run. Preserve supported parts and abstain on unresolved details.
5. **Save the review and report its status.** Keep the original output, decisions, and final result together. Document when review confirms the baseline. If review cannot run, name the blocker and report the baseline's status. Use the task’s scoring rules for any available output, including a partial review.

#### Prepare instructions for a separate reviewer
Put the relevant task-specific review criteria directly in the reviewer prompt. Include the visual checks, evidence required to change a call, and rules for abstaining or editing geometry. Give the reviewer aligned images and verified model evidence. Include the paired frozen Model-Only result when the launcher requires it. For a blinded repeat, keep target annotations and prior decisions and scores with the coordinator. Use the isolated prediction launcher in the section below for a fresh
blinded benchmark.
Before launch, compare the exact prompt and response schema with the selected task instructions so the reviewer can carry out and record each required check. Save the prompt, schema, and the source section and revision with the run. Record any planned change to the review instructions as part of the comparison.

---
## Fresh Blinded Benchmark Sessions

**When to use this section.** Fresh isolated sessions are required when producing blinded Agent-Only (AO) or Full Harness (FH) predictions for **benchmarking**—evaluation, comparison, or reporting of benchmark metrics. They are not required for ordinary interactive review, exploratory analysis, or routine non-benchmark Full Harness review in the current session. If you are unsure whether the current task is a benchmarking run, ask the user before creating prediction sessions or treating the output as benchmark evidence.

For every blinded AO or FH benchmark prediction, create a **new, independent agent session with no inherited conversation, memory, workspace, or tool state**, separately for each arm and replicate. Do not simulate a fresh session by asking the current conversation to ignore what it has already seen; a same-session prompt is not an isolated prediction session.

**Default procedure**

1. **Create a fresh session.** Use the host's session-spawning facility—for example a new agent/subagent, a new CLI/API session, or an isolated container/VM. If the configured benchmark launcher is available and selected, use it. Otherwise use any mechanism the environment exposes that gives the prediction agent an empty context.
2. **Stage only permitted inputs.** Give each session its own directory or workspace containing only its task prompt, output schema, and allowlisted inputs. AO receives the original query and unmarked views only. FH receives the unmarked views plus only the sealed Model-Only baseline paired to that same slide/ROI. Do not stage reference annotations, prior predictions, reports, workbook values, scores, adjudication notes, or other runs.
3. **Keep the coordinator outside the session.** The coordinator retains references and prior work. The prediction session must not read outside its staged workspace. Where the host cannot enforce filesystem or tool isolation, state that limitation, restrict staging and tool access as strictly as possible, and do not label the result “blinded” without qualification.
4. **Record provenance before scoring.** Save the session/agent ID, creation timestamp, model or agent route, confirmation that the session started with empty context, staged directory, task-file hash, input manifest and hashes, and confirmation that restricted files were not staged. Record the raw output path and SHA-256. Freeze all mode masks and session records before decoding or scoring reference annotations.
5. **Stop or report a blocker.** If a fresh session cannot be created, or an arm cannot meet the isolation requirements, report the blocker rather than silently falling back to the current session or an unisolated run. If a supposedly fresh session had access to restricted context, treat the run as contaminated/development-only and rerun it.

**What counts as fresh:** a new session with empty context, separate from the coordinator and from the other prediction arms. Changing the prompt in the current session, reusing a cached workspace, or passing reference/prior-prediction material through a helper tool does not meet this requirement. Session-local visual helpers or analysis tools are acceptable only if they receive only the session's staged inputs and no excluded context; record their use.

### Reference implementation: signed-in Codex packet transport

The launcher, packet runner, sandbox, and recording steps below are one reference implementation of the default procedure for local ChatGPT-backed benchmarks on macOS. They are not required: any agent or model can satisfy these instructions through another fresh-session mechanism that meets the same isolation, staging, and provenance requirements.

Run the launcher from a trusted coordinator outside the prediction session. Keep previous predictions, reports, reference annotations and adjudication notes with the coordinator. The model receives the original query, its declared output format and verified unmarked views of the frozen slide. Full Harness additionally receives the verified JSON prediction sealed by its own paired Model-Only worker. Agent-Only receives no model-worker output. Use `tools/pathology_benchmark/session.py` for virtual-slide sessions. The trust boundary is the launcher and its curated inputs. An unrestricted Codex chat that can read the repository, old output directories or remote shell cannot serve as a blinded session.

**In the signed-in Codex reference implementation, use Codex for Agent-Only and Full Harness.** On the local macOS coordinator, use the installed `codex` CLI with its existing ChatGPT account sign-in. `codex login status` should report that the CLI is logged in using ChatGPT. If it is signed out, complete `codex login` on the coordinator before starting. The packet transport reuses the login for a fresh ephemeral prediction context. It needs no separate OpenMHS OAuth registration or plan-access grant. The launcher checks the frozen executable hash and version and the local ChatGPT login; a failed check leaves the run unstarted.

Set `schema_version: 1`, `query` (original prompt), `source_digest` (captured slide digest), `model` (selected model ID) and `output_format` (prediction JSON instructions) in the design. Set `transport: codex_packet`. Add `codex_packet` with `codex_version` from `codex --version`, `codex_sha256` (SHA-256 of the executable), `reasoning_effort`, and `protected_paths` (absolute paths of reference annotations, earlier output directories, and evaluation destinations). The packet uses the design model unless the packet specifies a model. Declare `runs` using stable run IDs and arms `agent_only` (AO), `model_only` (MO), or `full` (FH). A Full Harness run must name its distinct Model-Only run ID in `paired_model_only`. Omit `max_output_tokens` for this transport.

Set `views` to an object keyed by view ID. Each value is a hash-bound single-view Agent Memory receipt relative to the inputs directory. Include only clean retained imagery for this source. Declare `initial_views` as an ordered list of IDs and `additional_view_budget` as the number of permitted new views. The launcher reconstructs each requested image from its retained captures, verifies its source identity and stages only the permitted view in a temporary packet. Prepare surrounding views in advance when navigation matters. For another view, the model returns `{"view":"ID"}` from the frozen allowlist. The coordinator opens that view and launches a fresh tool-free turn with the accumulated permitted images. Each final response is a JSON object in the `prediction` field. Use the same allowlist and budget for each comparable replicate.

The packet runner removes image metadata and disables shell, web search, connectors, inherited user configuration and memory. Its sandbox protects the study and input directories, paired Model-Only method run, references, earlier outputs, known workspaces and histories, and remote shell credentials. The trusted launcher passes the paired Model-Only prediction JSON as review data through the prompt for Full Harness only. It verifies the sealed worker result, and the Full Harness seal binds the paired Model-Only prediction and seal hashes. Unexpected tool events cause the packet run to fail. The CLI records the pinned model ID and version; it does not independently report a serving-model snapshot for these turns. Keep the Codex authentication on the local coordinator and run Model-Only inference on the approved analysis runtime.

```sh
python3 tools/pathology_benchmark/session.py init --root STUDY --plan DESIGN.json
python3 tools/pathology_benchmark/session.py predict --root STUDY --run agent-1 --inputs INPUTS --codex-executable CODEX_BINARY
python3 tools/pathology_benchmark/session.py seal-model-only --root STUDY --run mo-1 --method-run RUN --prediction-ref RESULT_REF.json --worker-ref WORKER_REF.json
python3 tools/pathology_benchmark/session.py predict --root STUDY --run full-1 --inputs INPUTS --codex-executable CODEX_BINARY
python3 tools/pathology_benchmark/session.py release-reference --root STUDY --reference REFERENCE --destination EVALUATION
```

For `codex_packet`, omit `--codex-executable` to use the installed `codex` on the local PATH if it matches the frozen hash and version. For approved manual image exports, use `images` inside `codex_packet` instead of the top-level `views`. Each image ID maps to its relative PNG/JPEG `path` and `sha256`, and includes `bounds_level0` as `[x, y, width, height]` and `mpp` as `[x, y]` where spatial geometry is required. Declare `initial_views` and `additional_view_budget` inside this manual packet. Inspect the exports for markup and verify their source and geometry before freezing. Use manual exports only where the authorized acquisition workflow permits them. The earlier `agent_only_packet` field remains supported for Agent-Only designs.

**Alternate explicitly selected transports.** Existing studies may use `chatgpt_subscription` via the separate official [Sign in with ChatGPT DevKit](https://github.com/openai/sign-in-with-chatgpt-devkit), or `api_key` via `OPENAI_API_KEY`. The hosted API-key transport is the legacy default for designs omitting `transport` and requires `max_output_tokens`; hosted ChatGPT plan usage omits that field. The DevKit uses Node.js 22.12 or newer, `--chatgpt-devkit`, optional `--chatgpt-node` and `--chatgpt-registration`, and its own browser plan-access grant. The local coordinator holds the access token only for the trusted hosted request. Existing Codex login and the separate DevKit registration are different authentication routes. Use the Codex packet transport for new local ChatGPT-backed benchmarks. A pending OAuth authorization is a sign to check the frozen transport and launcher. No automatic fallback to another transport occurs.

Use a new study design to switch transports. Keep existing frozen studies with the launcher version and transport under which they were created. The launcher accepts the legacy `plain` arm, `paired_plain` design field, and `seal-plain` command for compatibility. For Model-Only, run the isolated worker on only approved model assets and retained input. The method plan must bind `benchmark_session` with `design_sha256` from `STUDY/benchmark.frozen.json` and the declared `run` ID. Give the launcher a JSON prediction emitted by that worker and its worker receipt. For a region-proposal benchmark, follow the task-specific sealing and verification steps (`task.md#seal-and-verify-a-blinded-region-proposal`).

The launcher records responses and view IDs in each immutable seal. For a stopped run, use `fail --root STUDY --run RUN_ID --reason REASON` after its execution ends. The coordinator may score available predictions independently while other runs remain open. Keep the reference and evaluation destination within a protected location outside all prediction sessions. Record which output was scored and its review status. Treat revisions informed by evaluation feedback as development results. For a sealed-study audit, add `--verify-sealed-study` to check the prediction hashes, response IDs, paired Model-Only records, and Full Harness region-review verification and save `predictions.frozen.json`.

---
## Method Selection and Checkpoint Discovery

For new managed model runs, the method gate checks structured evidence and the user decisions for the exact selected scope. Source metadata and viewer health may be checked first. Use independent model and dataset documentation before inspecting checkpoint inventories, prior predictions or target references. The agent must verify scientific compatibility and accurately record the user's choices. The script checks the declared evidence and command sequence.

### Select the method and obtain approval

The request includes `required_labels`, a list of all individual requested classes or outputs. For example, a breast nuclear assessment may list nuclear instances, tumor nuclei, stromal nuclei and pooled inflammatory nuclei separately. A structure task requesting healthy glands and in-situ tumor must include both. Split a broad requested output into the actual labels and boundary definitions, and clarify ambiguous class meanings with the user before locking the route.

```sh
python3 tools/pathology_intake.py intake --request RUN/request.json
python3 tools/pathology_method_gate.py select-method --run-dir RUN --request RUN/request.json --record SELECTION.json
```

Supply `model`, `method_id`, `method`, `scope`, `domain`, `preprocessing`, `target_organ`, `target_stain`, `starting_weights`, `task_head`, `adaptation_route`, X/Y `model_mpp` and `physical_context_um`. Map each endpoint ID to its individual label/boundary definition in `endpoints` and to its exact intake label in `target_labels`. The target labels must cover the intake list exactly. Cite independent `evidence` as `{source, finding}` entries. Set `independent: true` only after selecting without prior pipeline or target feedback. The gate returns `WAITING_SELECTION_APPROVAL` and the proposed scope. In Codex chat, present the model, label inventory, intended scale, starting weights and adaptation route. Record the user's actual approval or a decision to stop (use `--decision stop`). A revised selection requires a new run route and preserves the earlier record.

```sh
python3 tools/pathology_method_gate.py decide-selection --run-dir RUN --decision approve --approval "User's approval of selection"
python3 tools/pathology_method_gate.py discover-checkpoint --run-dir RUN -- LOOKUP_COMMAND ARGUMENTS
python3 tools/pathology_method_gate.py record-checkpoint --run-dir RUN --record CHECKPOINT.json
```

### Check every requested endpoint

The discovery wrapper checks the approved selection before executing the optional lookup command. Call it without a command before lookup through a connector. Check actual trained heads, preprocessing, provenance and exclusions. During a blinded run inspect permitted implementation and provenance records while keeping earlier predictions and references sealed.

- For a model checkpoint, supply `status` (`compatible`, `incompatible`, or `unavailable`), `evidence`, `training_provenance`, and `exclusions` (`clear`, `uncertain`, or `blocked`) with `exclusion_evidence`. If available, provide the verified `sha256` and `provenance` even when only some outputs are usable. For a genuine retrieval route requiring no checkpoint, use `status: not_required` and explain the rationale.
- Supply `endpoint_review`, keyed by the selected endpoint IDs. Each entry identifies the actual label and boundary, target-domain training/validation evidence, and candidate adaptation data or justification for direct execution. Set `label`, `boundary`, `tissue`, `stain`, `sampling`, `context`, and `validation` independently to `matched`, `limited`, `missing`, or `unknown`. Provide `training_labels`, `training_domain`, `validation_evidence`, `evidence` (including sources), and `adaptation_candidate` for every endpoint. Supply `limitation` for any gap. Provide the actual `output_label` when the endpoint is usable. A usable endpoint needs matching label, boundary, stain, sampling and context, plus matched or limited tissue compatibility. Validation or tissue limitations must be disclosed.
- Use `status: compatible` only if all checks match for all endpoints, the dataset exclusions are clear, and `output_labels` maps the actual labels to every selected endpoint. Broad pooled classes, unfamiliar tissue or insufficient training/validation evidence require an explicit gap assessment. When a checkpoint falls short, supply `shortfall`. The gate requires adaptation research before the user can accept limited weights.

For a compatible checkpoint, the gate returns `WAITING_CHECKPOINT_DECISION`. Present the full compatibility review and any optional improvement route. Record the user's decision (`use_existing`, `research`, or `stop`). Native execution uses the verified checkpoint directly after the user accepts it. A known prohibited checkpoint cannot be used as a fallback.

```sh
python3 tools/pathology_method_gate.py decide-checkpoint --run-dir RUN --decision use_existing --approval "User accepts verified checkpoint"
```

### Investigate adaptation and obtain a decision

When the checkpoint falls short or the user requests adaptation research, investigate eligible supervision for every missing endpoint. Check dataset annotation meaning, access and license, patient or specimen independence, exclusions, sampling, scope, rare classes and look-alikes. Verify the permitted starting weights. Compare direct target-tissue training and intermediate task training where relevant. For incomplete direct sampling, consider a separately approved compatible scale or checkpoint before limiting the task.

- For a viable plan, set `outcome: viable`, `starting_model`, `method_id`, `approach`, `supported_scope`, `unsupported_scope`, and `validation`. For blocked research, set `outcome: blocked`, `search_summary` and `remaining_gap`, and include a specific `verification_step` where applicable. Record every investigated dataset even if it cannot supervise the locked route.
- For every entry in `datasets`, supply `source` (unique name), `role`, `label_mapping`, `license`, `overlap`, `evidence`, `endpoint_ids`, `training_eligible` (Boolean), and `concerns` (`finding`, `impact`, `resolution`, and Boolean `blocks_training` for each concern). A dataset with a fitting blocker cannot be marked eligible. Keep data access, calibration and independent evaluation constraints explicit.
- Supply `endpoint_plan` keyed by every selected endpoint. Each entry has `strategy: adapt`, `retain`, or `unsupported` and `evidence`. For `adapt`, list eligible dataset source names in `datasets` that map to that endpoint. For `retain`, the existing checkpoint must support that endpoint. For `unsupported`, supply `limitation`. A viable proposal must adapt at least one endpoint.
```sh
python3 tools/pathology_method_gate.py propose-adaptation --run-dir RUN --record PROPOSAL.json
```
The gate returns `WAITING_ADAPTATION_DECISION` with the per-label plan and options. In Codex chat, present the candidate datasets, existing checkpoint's usable and missing outputs, the planned adaptation stages and all unresolved limitations. Offer the user these applicable choices. Approve fitting on the proposed data, use the existing checkpoint with disclosed limitations, keep searching, verify a blocked candidate, or stop. A partial proposal must explicitly identify every unsupported label and what evidence would be needed to cover it. Do not silently collapse the task to the supported class.

Wait for authorization before downloading adaptation data or fitting. Reuse existing authorization only when it clearly covers that stage, proposal and limitations. Record the scope with `--accept-limitation ENDPOINT_ID` for each unsupported endpoint or retained endpoint with disclosed limitations. If the user declines fitting and accepts the existing checkpoint, `decide-adaptation --decision use_existing` requires a verified usable checkpoint and explicit acceptance of each limited/unsupported endpoint. A known prohibited or unavailable checkpoint is ineligible. Record `keep_searching` to investigate further within the locked route and submit a revised proposal for a new user decision. Use `stop` to end the route. A blocked candidate verification step does not authorize fitting. Start a new route with user approval if the locked model, scale, endpoint scope or adaptation approach changes.

```sh
python3 tools/pathology_method_gate.py authorize-adaptation --run-dir RUN --approval "User approves proposed adaptation"
python3 tools/pathology_method_gate.py run-adaptation --run-dir RUN -- FITTING_COMMAND ARGUMENTS
# Alternative to authorization when the user chooses available weights:
python3 tools/pathology_method_gate.py decide-adaptation --run-dir RUN --decision use_existing --approval "User accepts existing weights" --accept-limitation ENDPOINT_ID
```

### Verify and accept fitted weights
Use `run-adaptation` for the approved fitting commands; successful execution is recorded in the route. After fitting, `record-adapted-checkpoint` requires the verified `sha256`, `provenance`, `training_provenance`, `exclusions` and `exclusion_evidence`, and the same per-endpoint `endpoint_review` used for discovery. Supply run-local hash-bound JSON receipts `training_record` and `validation_record`. Both records contain `checkpoint_sha256`. The training record includes `method_id`, sorted `adapted_endpoints` and sorted `training_sources` matching the approved adaptation. The validation record contains `endpoints`, mapping every selected endpoint to its validation finding or disclosed gap. Report the actual data, checkpoint, model outputs, validation and remaining limitations. Fitting approval alone cannot authorize a final method plan.

```sh
python3 tools/pathology_method_gate.py record-adapted-checkpoint --run-dir RUN --record FITTED_CHECKPOINT.json
python3 tools/pathology_method_gate.py decide-adapted-checkpoint --run-dir RUN --decision use_adapted --approval "User accepts fitted checkpoint"
```

The gate returns `WAITING_ADAPTED_CHECKPOINT_DECISION` after the fitted checkpoint record. Present its results and remaining limitations in Codex chat. Use `--accept-limitation ENDPOINT_ID` for each remaining limited or unsupported endpoint (or `--decision stop` to decline). A usable checkpoint and the recorded decision permit the final method plan. Its weights, endpoint IDs, supported status and actual output labels must match the accepted checkpoint. Include all limitations in the plan and report, and abstain on unsupported outputs. The gate never substitutes a user decision for verified label or geometry support. Commands append to `method_route.jsonl`; when moving a run to the server preserve the request and route together. Historical routes remain verifiable under their original rules. New plans require the approval and per-endpoint gates.

For extra views, the coordinator attaches only the requested image ID from the frozen packet and repeats the same query with the accumulated approved images. Each step uses an ephemeral tool-free Codex turn. The seal records the views and thread IDs used by the replicate. The same design can retain managed Model-Only and Full Harness runs. Only the declared Agent-Only slots use the manual packet. Reference release checks that the reference location was protected by the manual packet design.

---
## Acquisition & Run Readiness
Use these run-bundle steps for Model-Only and Full Harness executions. Agent-Only benchmark predictions use the session seals described above. Run task intake before viewing pixels. The request records schema version 1, the original query, source digest, `source_kind: physical|virtual_slide`, and the task type. The allowed task types are assessment, region selection, diagnostic navigation, navigation, retrieval, and acquisition check. Record run-local evidence as `{path, sha256}` references. The path locates the file relative to the run directory. The SHA-256 is the file fingerprint the checker uses to confirm it has the exact recorded file. A frozen plan binds the intake, recipe, task family, declared endpoints, input scale and physical context, adapter, and trained weights. The run check verifies plan integrity and captured-input compatibility. A plan marked `purpose: baseline` can run and its verified outputs can be shared. The readiness check returns `RUN_READY`.

Run virtual inference in `virtual-viewer/memory_worker.py`. The worker uses only verified captured inputs and declared assets, and records an exact hash for each output. Bind the worker receipt and result with `verify-result`. `pathology_intake.py verify` checks acquisition and output provenance. `publish` checks artifact integrity and preserves existing files.
```sh
python3 tools/pathology_intake.py intake --request REQUEST.json
python3 tools/pathology_method_gate.py freeze --run-dir RUN --plan RUN/plan.json
python3 tools/pathology_method_gate.py check --run-dir RUN
python3 tools/pathology_method_gate.py verify-result --run-dir RUN --result RESULT_REF.json --worker WORKER_REF.json
python3 tools/pathology_intake.py verify --run-dir RUN
python3 tools/pathology_method_gate.py assess --run-dir RUN
python3 tools/pathology_method_gate.py publish --run-dir RUN --artifact overview --destination OUTPUT.png
```
**Model and dataset provenance**: Preserve the original user query in intake. Keep any dataset directions in the relevant agent prompts. Record the source and version of datasets actually
used, their roles, and any patient or slide overlap affecting the evaluation. Use `purpose: baseline` for a released model applied without fitting and `purpose: adaptation` for training or fine-tuning during the run. Record the model, starting weights, runtime, and any fitted checkpoints and cutoffs. Freeze the pipeline before target inference. Keep target annotations and evaluation feedback outside model selection for a blinded comparison.


---
## Performance & Next Steps
Return verified results with the model's actual output labels and scope. `assess` evaluates available evidence separately from result availability. It reports `MEETS_TARGETS`, `NEEDS_IMPROVEMENT`, `NOT_EVALUATED`, or `INSUFFICIENT_EVIDENCE`, together with metrics, limitations, and next steps. Results with verified provenance remain available when they miss a target or score below a matched baseline. For a comparative study, declare the patient-disjoint splits, prior test exposure policy, trial budget, and target metrics in advance. Bind the test predictions, calibration evidence, model, and thresholds in `method_evaluation.json`. The checker recomputes patient-balanced AUROC, sensitivity, specificity, balanced accuracy, and matched-baseline AUROC change where supported by the evidence. For other outputs, record relevant measurements and limitations in the report.

If results are unsatisfactory, state which targets were missed or which evidence is unavailable. Describe the failure mode, the next change, the patients or annotations required, the comparison baseline, and the metric and criteria for success. Separate calibration from test data. Preserve the original output and repeat authorized comparisons within the task budget. Use `record-failure` to append to the failure history in external application state. Keep this data outside the checkout. The default is `~/.local/state/openmhs/pathology/failure-history.jsonl`. Set `OPENMHS_FAILURE_REGISTRY` to the absolute external file path when the viewer, worker, and command-line tools need to share another location.

For an existing installation, preserve the complete history at the new location so frozen runs still verify. For a fresh installation with no previous history, run `python3 tools/pathology_method_gate.py init-history` once. Use a stable task family across attempts. With withheld ground truth, use `review-history --task-family FAMILY` and the approved redacted handoff.

**Optional head-to-head comparison**: When the user requests a model comparison, define the candidate pipelines, common development cases, and selection metrics before validation. Preserve the scores, checkpoints, and rationale for the choice before target inference. Record any missing evidence or prior case exposure that limits the comparison.
