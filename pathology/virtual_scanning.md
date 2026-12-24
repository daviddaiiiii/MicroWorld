# Virtual Viewer Acquisition & Development

## Start Task & Resolve the Selection
Complete root task intake `../AGENTS.md#mandatory-task-intake` before inspecting specimen pixels or choosing regions. Use the restricted server agent API for calibrated positioning, capture, scan control, and memory reads. Preserve the user's selection and keep their viewport independent unless they enable Follow agent.
Retrieve the current selection with the virtual `get_latest_visual_prompt` and check active Agent Memory. The prompt supplies geometry. Capture the field before inspecting it. A cleared selection remains cleared. When the current request authorizes exploration, begin a bounded scan without an ROI and record any agent-selected analysis area separately. Leave old prompts and cleared memory out of the new scan.
Use only retained Agent Memory for specimen imagery and model inputs. `get_slide_overview` and `get_slide_region` return captured pixels and leave
unseen areas blank. The human overview, raw slides, display and DZI endpoints, ROI snapshots, screenshots, imported annotations, and historical feature caches are outside this input path.

---
## Plan Scope & Sampling
Use the pathology toolbox's model catalogue in `main.md` and task guide in `task.md` to independently verify a model and its input requirements before searching checkpoint inventories, reviewing prior pipelines, or acquiring model inputs. Record that choice through the [method gate](harness.md#method-selection-and-checkpoint-discovery). For a metadata-only request or a blocked model route, skip scanning. If a checkpoint falls short, investigate adaptation before reporting the blocker. An explicit scanning-only test can defer model selection, adaptation, and evaluation. Record the provisional input geometry and return only acquisition evidence for that test.
Record the task, purpose, requested bounds, proposed analysis bounds, prediction core, context margin, objective, required MPP, overlap, traversal, field budget, and stopping rule. Choose spatial extent from the request and model needs. “Tissue-level” describes output granularity and “on this slide” identifies the source. Whole-slide coverage requires an explicit whole-slide scope or a model endpoint that needs it.
| Request | Acquisition scope |
| --- | --- |
| Nuclear/cell task with an ROI | Cover the ROI at the required resolution and add the documented model context. |
| Structure/tissue task with a broad ROI | Start from the user's ROI. Compare it with the model's physical input and determine whether it calls for the same bounds, bounded extra context, or a contiguous subset. |
| Explicit segmentation of the entire ROI | Cover the entire ROI at the required resolution and capture context separately. |
| Structure/tissue task without an ROI | Scout for a tissue-containing seed and capture a bounded contiguous region around it. |
| Explicit entire-slide segmentation, exhaustive search, or a complete slide-bag endpoint | Record why full coverage is required and use a systematic whole-slide plan. |

**Match the physical input**: Use the recorded X/Y MPP to convert a physical target into level-0 slide coordinates. Ask for the source scale if missing and required for calibrated acquisition. Configure the camera before the first capture. Its 2000 × 1500 sensor has approximately the following footprints in µm:
| Objective | Field of view (µm) |
| --- | --- |
| 2.5× | 8000 × 6000 |
| 5× | 4000 × 3000 |
| 10× | 2000 × 1500 |
| 20× | 1000 × 750 |
| 40× | 500 × 375 |
| 60× | 333 × 250 |

The objective label and screenshot zoom do not establish source scale. Honor the requested objective if one is supplied and record it. Otherwise, choose an objective appropriate to the input reference. Verify that retained sampling supports the model's resolution after preprocessing.
Use the model catalogue in `main.md` to find an input reference for the task head. Inspect an example when available and check its provenance. Record the reference source, pipeline, source/model MPP, input dimensions, physical extent, prediction core, valid-output border, and surrounding context. Match physical scale before resizing. An encoder's tensor dimensions alone do not specify a downstream model's context. Determine compatibility from the documented organ, stain, labels, and checkpoint.
At 40×, a square about 1.1 mm across takes roughly 3 × 4 fields at 10% overlap before edge clipping. Use this geometry as an example for a provisional scanning-only tissue demonstration around 1 mm across. Use the actual task-head requirements for model-bound acquisition.
If a verified core/context pair is missing, use documented geometry or an official dataset or model example. Verify rights before importing an asset, record access limitations, and keep reference examples separate from the current specimen.

**Keep the original ROI and analysis bounds**: Compare the original ROI's physical extent, composition, and available surroundings with the task-head input. Record the original prompt ID and geometry, and identify how the chosen bounds relate to them.
- **Same bounds.** The ROI supplies the prediction core. Capture it as selected, adding the documented border where needed.
- **Expanded bounds.** Keep the requested output extent and capture a bounded extension for missing model context. Mark outside-ROI fields as context-only.
- **Subset bounds.** For a broad or heterogeneous ROI, choose a contiguous subregion when the saved evidence and task-head input justify it. Record the portion of the original ROI left unanalyzed.
An explicit full-ROI request requires acquiring the entire ROI at the required sampling. Preserve the original selection under all three choices.

---
## Capture, Reassess, & Stop
**Scout a local region**
1. Within a broad ROI, start at a suitable seed retained in active memory or at the ROI's geometric centre. With no ROI, start from the stage position explicitly set for this request or the slide's geometric centre. Random exploration requires an explicit request.
2. Move with `move_agent_stage`, acquire with `capture_agent_field`, and inspect the saved capture before choosing the next move. Save each field, including blank fields. Stage motion reveals no pixels. Captures are immutable and checksum-bound. Lower-power scouting still requires follow-up captures at the model's required resolution.
3. Explore centre-out along nearby cardinal or diagonal directions, or in a spiral. Clip scouting to the selected ROI when present. If repeated probes are mostly background, widen spacing or probe a geometrically chosen sector. Record direction changes and gaps left unobserved by jumps.
4. Use geometry, user bounds, and documented automated foreground-occupancy measurements to steer mechanical acquisition. Keep occupancy measurements separate from pathology predictions. Ranking disease-directed seeds or selecting a smaller area for a specimen finding requires predictions from a declared compatible model with verified inference evidence.
For a general ROI or a request without an ROI, stop scouting at **24 distinct fields or two minutes**, whichever comes first, unless a different finite budget was justified before starting. Stop earlier when a useful seed and neighbouring context are found. If the budget expires, report an inconclusive bounded search. Ask for a more precise location or further bounded acquisition if needed. A bounded scout that finds no tissue leaves the rest of the slide unassessed.

**Complete local coverage**: Grow context from the seed using a centre-out spiral or nearest-frontier exploration. Use a serpentine fill to complete a bounded rectangle. Keep physical hardware and focus commands outside the virtual workflow.
Reassess after each small group of fields. Record revised bounds and the reason before changing them. Use the saved fields and documented context requirements to decide whether to fill a gap, add context to a truncated structure, or use a smaller contiguous region within a broad ROI. Check a neighbouring field if needed to distinguish an internal gap from the edge. Fill gaps inside the chosen analysis target.
For a broad ROI or unscoped tissue scanning test, default to one bounded context window and at most **36 distinct context fields** in addition to scouting. This is an operational ceiling. Justify a different finite budget beforehand when the explicit scope or input requirements call for one. Stop expanding when the needed context is captured, even if tissue continues past the boundary or some output classes have yet to appear.

**Run a planned scan**: `plan_agent_scan` supports a serpentine rectangle. Use individual move, capture, and memory reads for adaptive scouting or other traversal orders. For a chosen local rectangle, supply `task='tissue'` or `'structure'`, local `bounds`, and a `reason` describing the scope and input reference. Start it with `control_agent_scan`. Reserve `task='wsi'` for an explicitly whole-slide request or an endpoint requiring full coverage. Preserve each capture's actual bounds if its physical footprint crosses an ROI edge. Record which captures support the prediction core and which provide context only.
Stop when saved captures cover the chosen bounds and required context at the planned sampling, or when the budget or user stop condition is reached. The agent tracks budgets and capture roles in the run record. Record the original prompt and bounds, analysis bounds, physical extent, scout and context fields, capture count, remaining gaps, and stop reason. Bind the record to the active memory and slide digest. If the user stops the scan, record cancellation and wait for a new instruction before resuming. Coverage records describe where pixels were acquired. Report findings only for the area supported by the executed model.

---
## Export Inputs & Verify Provenance
Use `virtual-viewer/pipeline.py prepare` or `virtual-viewer/memory_export.py` to export model inputs from Agent Memory. Retain the receipt, slide digest, original prompt/ROI geometry, level-0 bounds, effective MPP, and pixel checksums. Run model adapters through `virtual-viewer/memory_worker.py --method-run RUN` with a frozen plan and adapter and weight receipts. The worker checks readiness before reading captures and receives only the declared inputs, model assets, and output directory. Verify effective MPP after preprocessing and record the actual field of view.
Use the [run verification steps](harness.md#acquisition--run-readiness) to verify that the outputs come from the declared model and retained inputs. Report the actual model outputs, analyzed scope, available performance evidence, limitations, and next recovery or comparison step where needed.

**Whole-slide tile-bag evidence**: For `wsi_tile_bag` inputs, retain the slide identity, source prompt, separate captured-memory overview, executed level-0 tile coordinates and pixel digests, and tile-to-slide aggregation. Keep the source prompt associated with the request in the Analysis panel as the agent navigates. Freeze the checkpoint and scoring rule before inference. Run the task adapter in `virtual-viewer/memory_worker.py` on memory-exported tiles with verified preprocessing. The verifier `../tools/pathology_wsi.py` checks output hashes, tile geometry, feature shape, logits, score, cutoff, and reported label. Retain the coverage artifact and describe unsampled areas. Label a coverage overlay separately from any model-derived lesion map.

---
## Server-Only Model Boundary
`virtual-viewer/` is model-neutral infrastructure. Keep model-specific code and artifacts in the server workspace outside the tracked viewer directory. This includes trainers, inference runners, samplers, checkpoint discovery, dataset reference records, task-head selection, and model adapters. Server-resident adapters may consume the generic memory export and worker contract.
Use `ssh microscope-gpu` from the Mac and the server's registered deployment at `~/.config/openmhs/viewer.json` to locate the workspace. Keep connection values out of source, manifests, docs, logs, and commits. Use the private connection for viewing and control. Leave other users' jobs under their control. Originals, prompts, runtime state, annotations, models, training data, and run artifacts stay outside version control. Run the [viewer checks](../virtual-viewer/README.md#verification) after changing coordinates, selections, Agent Memory, or the repository boundary.
