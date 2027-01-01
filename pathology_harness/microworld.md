# MicroWorld viewer integration

Use [harness.py](harness.py) for intake, approvals and verification and [virtual_scanning.md](virtual_scanning.md) for capture. This guide supplies the viewer commands and deployment paths.

Open **Virtual Slides**, choose **GPU server** or **local storage**, and open a slide. Select an ROI when the request refers to a specific region. Start an agent session pinned to that storage. Load harness.py and use the project MCP configuration. To configure the viewer connections from the checkout:
```sh
python3 Runtime/virtual_agent.py "$PWD" configure
```
The two virtual MCP services in the resulting project configuration are independent. `microworld_virtual_local` accesses the local library, and `microworld_virtual_server` accesses the registered GPU server via MicroWorld's tunnel. Both expose the same restricted navigation and acquisition tools. The physical microscope uses the `microworld` service. Select the service from the user's requested source and storage. `get_viewer_health` confirms the storage, `list_virtual_slides` identifies the active slide, and `get_latest_visual_prompt` returns its current selection geometry only.

## Server-resident analysis
Use an installed Docker image with Python 3 and the selected model dependencies. Check the image ID and record it in the method plan as `worker_image`. Register the approved image once with `python3 virtual-viewer/pathology_server.py select-worker-image sha256:IMAGE_ID`. This probes the image without a model or slide and preserves the coordinator Python selection. Preflight reports whether the registered image is available. For an explicit run, use `--image sha256:IMAGE_ID` or set `MICROWORLD_WORKER_IMAGE` on the coordinator. The worker uses only local images and rejects mismatches with the frozen plan. GPU trials need a compatible container runtime and `--cuda`. Keep model dependencies in the image and pass individual weights and code explicitly.

Check the registered deployment before using remote artifacts.
```sh
python3 virtual-viewer/pathology_server.py preflight
```
The server helper runs a checksum-verified MicroWorld workflow release inside the registered workspace. Install it once with `python3 virtual-viewer/pathology_server.py install`. This adds a content-addressed release under `runtime/microworld-pathology` without replacing the live viewer. If the registered analysis runtime fails its imports, verify an existing compatible Python environment and register it only for MicroWorld with `python3 virtual-viewer/pathology_server.py select-runtime /absolute/server/python`. The existing OpenMHS registration stays in place. Start the private, read-only verification service with `python3 virtual-viewer/pathology_server.py start-results` after installing the release and verifying the runtime. MicroWorld forwards its analysis requests to this service, which uses the current workflow verifier. The preflight shows the effective CUDA runtime and the state of the generic workflow release. Relative paths in its arguments are evaluated inside the registered server workspace. To see the preparation or worker options:
```sh
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --help
python3 virtual-viewer/pathology_server.py run --analysis-runtime virtual-viewer/memory_worker.py --help
```
For a new case, use a unique run ID. Keep the original task request, method selection and checkpoint route in a planning directory under the server workspace before acquisition. Run the intake and method gate there. The `prepare` command creates a new evidence directory, so copy the planning directory's request, route ledger and supporting records into it after preparation, preserving relative paths and hashes. Keep the method choice locked. Do not overwrite previous runs. Example command forms, with `CASE`, `PROMPT`, `ORGAN`, `STAIN`, and input resolution replaced by the values determined from the request and model:
```sh
python3 virtual-viewer/pathology_server.py run pathology_harness/scripts/pathology_intake.py intake --request runs/planning/CASE/request.json
python3 virtual-viewer/pathology_server.py run pathology_harness/scripts/pathology_method_gate.py select-method --run-dir runs/planning/CASE --request runs/planning/CASE/request.json --record runs/planning/CASE/selection.json
```
The gate returns a transcript-bound `approval_request` with a numbered prompt and request code. Present `approval_request.prompt` verbatim in an assistant message in the Paseo conversation and wait for the user-role reply with the option number; a short reply such as `1` or `APPROVE 1` is enough. Approval decisions (`decide-*` and `authorize-adaptation`) are blocked through `pathology_server.py run`; run those commands in the user Paseo session with access to the route directory and `PASEO_AGENT_ID` so the harness can verify the user transcript itself. Do not pass agent-written approval text with `--approval`. Use the remaining verification commands from harness.py with the same server prefix.
After capture, use the configured deployment's viewer data directory (normally `virtual-viewer-data`) and canonical run location. For an ROI:
```sh
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --run-dir runs/virtual_viewer/CASE prepare --data-dir virtual-viewer-data --prompt-id PROMPT --task structure --organ ORGAN --stain STAIN --input-mpp X Y
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --run-dir runs/virtual_viewer/CASE preflight
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --run-dir runs/virtual_viewer/CASE stage
```
The server-local stage verifies files in place. For WSI/tile-bag methods, use `memory_export.py` with the captured bounds and required input MPP, retaining the associated prompt and coverage evidence. For each chosen endpoint, complete the run-readiness and verification sequence in `harness.py` in the server run directory, using the same `pathology_server.py run` prefix or a shell on the registered server. Freeze the method plan against the request, route, captured memory and declared model assets. `memory_worker.py` must run with `--analysis-runtime` and the allocated GPU when the selected model requires CUDA. Give it the explicit memory bundle, method run, adapter, model assets and output path. The worker stages verified inputs in a fresh, unprivileged container with read-only inputs and no external network. Verify the result and worker receipt, collect the portable result through `pipeline.py collect`, complete overlay review and run `pipeline.py verify`. The Analysis panel reads the same server-resident run records and shows only verified result artifacts.
Use the model-specific adapter and weights on the server according to the method gate. Queue long work in an owned tmux session if necessary. The viewer does not launch an arbitrary model automatically when a slide opens. A new pathology request supplies the target endpoint, source and scope.


## Keep prior artifacts outside agent-accessible paths
Before a new prediction session, move ground truth, references, prior predictions, prior reports, prior runs and cached outputs outside the agent-accessible workspace and prediction input directory. The coordinator owns a separate archive directory reachable only by the coordinator:
```sh
python3 pathology_harness/scripts/pathology_isolation.py check --path AGENT_WORKSPACE --path INPUT_DIR
python3 pathology_harness/scripts/pathology_isolation.py guard --workspace AGENT_WORKSPACE
python3 pathology_harness/scripts/pathology_isolation.py quarantine --workspace AGENT_WORKSPACE --apply
```
The single coordinator-owned archive defaults to `~/.microworld/prior-artifacts` (override with `MICROWORLD_PRIOR_ARTIFACT_ARCHIVE`); the Paseo benchmark launcher rejects inputs, outputs or workspaces that overlap that archive. Keep the archive outside the Paseo agent workspace. Run the same commands on the server with `pathology_server.py run pathology_harness/scripts/pathology_isolation.py ...`. A dry run lists matching paths without moving anything. `--apply` moves them without deleting and writes `quarantine_manifest.json` in the archive. Never put the reference, annotations, previous predictions or scoring results in the prediction session workspace, its input directory, or an allowlisted view. Use the staged prompts in [benchmark_prompts.md](benchmark_prompts.md) so prediction and scoring run in separate sessions.

## Local slide storage
The local virtual MCP service supports the same calibrated navigation, capture, memory and run status tools. The capture-only exports use the local viewer environment and data directory. For a source checkout, for example:
```sh
virtual-viewer/.venv/bin/python virtual-viewer/pipeline.py --run-dir virtual-viewer/data/runs/CASE prepare --data-dir virtual-viewer/data --prompt-id PROMPT --task structure --organ ORGAN --stain STAIN --input-mpp X Y
```
The coordinator requires a local Docker engine and a verified worker image. `pipeline.py stage` supports hash-verified transfer of bounded local capture inputs to the registered server, following the server preflight; model plan, provenance and results must be managed and verified in the server run. For the integrated GPU analysis panel and result publication, use a server-resident slide workspace. Local model execution and automatic synchronization of a completed GPU run back into local storage are not currently provided.
