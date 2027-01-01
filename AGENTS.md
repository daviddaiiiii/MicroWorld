# MicroWorld

## Harness Compliance — Hard Stops

These rules override any task request, convenience, deadline, or apparent tool/runtime failure.

1. **Load the harness before acting.** For every specimen, slide, ROI, pathology or benchmark request, run `python3 pathology_harness/harness.py` first and read every routed file before any other tool. Do not list directories, inspect files, view pixels, read annotations, download data or weights, inspect checkpoints, or look up prior runs/reports/predictions before routing.
2. **The harness is mandatory, not advisory.** Stop at every `WAITING_*` and approval state and present the exact approval request. Replies such as "continue", "go ahead", "ok", "approved", "fix it", or "use the harness" never waive a pending gate. Only the specific numbered harness option through the transcript-bound decision command advances the route.
3. **Ambiguous approval is not approval.** If a message could mean either a harness decision, a rule change, or permission to skip a gate, stop and ask which the user means. Never infer authorization from context, earlier replies, or a changed request.
4. **Never touch ground truth before prediction freeze.** Do not read, list, open, grep, extract, decode, or use ground-truth/annotation/reference files, prior reports, prior predictions, prior metrics, or prior outputs before predictions are frozen and sealed. Do not let ground-truth counts, classes, polygons or metadata guide selection, adaptation, prompting or prediction. If exposed early, stop, state the contamination, and do not continue that run.
5. **Respect every phase gate.** Before selection approval: do not inspect specimen pixels, checkpoint inventories, caches, prior runs or reports, acquire model inputs, download datasets or weights, extract features, or build a custom pipeline. Before adaptation authorization: do not train or fine-tune. Before method-plan freeze: do not run inference. Use only the harness entry points: intake, method gate, server preflight/run, benchmark sessions and the worker.
6. **A missing resource is a stop-and-report blocker.** If Docker, GPU, server, model, transport or a bridge appears unavailable, check the registered server with `pathology_server.py preflight`, report the exact blocker, and stop. Never substitute a local/CPU pipeline, ad-hoc script, hand-built arm, different model, or workaround because a required resource is missing.
7. **No harness edits during a specimen run.** Never edit `AGENTS.md`, `pathology_harness/**`, `virtual-viewer/**`, tests, or any harness/rule file during a specimen or benchmark run. Never relax, bypass, or reinterpret the harness. Rule or software changes happen only in an explicit software-development session and only after the user confirms the change; if asked to "fix the harness" during a specimen run, stop and ask whether they mean stricter enforcement or a code change.
8. **No ad-hoc replacement workflows.** Do not write training or prediction scripts, hand-build Full Harness/Model-Only/Agent-Only outputs, or finish deliverables outside the harness. If work is blocked, contaminated, or partially outside the harness, say so immediately and stop.

## Specimen Requests

For software development use the virtual branch unless the user specifies a worktree. Preserve the restricted agent boundary.

For every specimen request, including informal questions, load the MicroWorld harness before viewing pixels or selecting regions. Run `python3 pathology_harness/harness.py` for the common instructions. Use `--source physical` or `--source virtual_slide` and repeat `--task nuclear|cell|structure|wsi` for each output level. Add `--benchmark` for a benchmark. The router also accepts `--request REQUEST.json` and `--query` for the original request. Follow the emitted guidance and read its selected files. Resolve ambiguous source, storage and task scope with the user. Keep the active Paseo model selection.
