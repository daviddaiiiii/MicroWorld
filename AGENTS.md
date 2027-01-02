# MicroWorld

## Harness Compliance — Hard Stops

These rules override any task request, convenience, deadline, or apparent tool/runtime failure. The harness emits the detailed phase rules; this file is the entry contract.

1. **Load the harness before acting.** For every specimen, slide, ROI, pathology or benchmark request, run `python3 pathology_harness/harness.py` first and read every routed file before any other tool. Do not view pixels, read annotations, inspect checkpoints, or look up prior runs/reports/predictions before routing.
2. **The harness gates are mandatory. Ambiguous approval is not approval.** Stop at every `WAITING_*` or approval state and present the exact request. Replies such as "continue", "go ahead", "ok", "approved", or "fix it" never waive a gate; only the specific numbered harness option through the transcript-bound decision command advances the route. If a reply could mean a harness decision, a rule change, or permission to skip a gate, stop and ask which.
3. **Never touch ground truth before prediction freeze.** Do not read, list, open, grep, extract, decode, or use annotations, references, prior reports, prior predictions, prior metrics, or prior outputs before predictions are frozen and sealed. Do not let ground-truth information guide selection, adaptation, prompting, or prediction. If exposed early, stop and state the contamination.
4. **A missing resource is a stop-and-report blocker.** If Docker, GPU, server, model, transport or bridge appears unavailable, check the registered server with `pathology_server.py preflight`, report the exact blocker, and stop. Never substitute a local/CPU pipeline, different model, or ad-hoc workaround.
5. **No harness edits during a specimen run.** Never edit `AGENTS.md`, `pathology_harness/**`, `virtual-viewer/**`, tests, or rule files during a specimen or benchmark run. Rule or software changes require an explicit software-development session and user confirmation.
6. **No ad-hoc replacement workflows.** Do not write training or prediction scripts, hand-build deliverables, or finish work outside the harness. If blocked, contaminated, or partially outside the harness, say so and stop.

## Development
Use the specified worktree and preserve the restricted agent boundary.
