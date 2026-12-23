# Using the pathology agent in MicroWorld
Open **Virtual Slides**, choose **GPU server** or **This Mac**, and open a slide. Select an ROI when the request refers to a specific region. Use **Open Codex** in the viewer header to start a session pinned to that storage. The agent receives the project's `../AGENTS.md` instructions. You can also use a Codex client opened at the MicroWorld checkout after running:
```sh
python3 Runtime/virtual_agent.py "$PWD" configure
```
The two virtual MCP services in the resulting project configuration are independent. `microworld_virtual_local` accesses the Mac library, and `microworld_virtual_server` accesses the registered GPU server via MicroWorld's tunnel. Both expose the same restricted navigation and acquisition tools. The physical microscope uses the `microworld` service. Select the service from the user's requested source and storage. `get_viewer_health` confirms the storage, `list_virtual_slides` identifies the active slide, and `get_latest_visual_prompt` returns its current selection geometry only.

Before acquiring pixels, complete the mandatory task intake in `../AGENTS.md#mandatory-task-intake` and, for a model-bound request, in independent method selection `harness.md#method-selection-and-checkpoint-discovery`. Then configure the calibrated virtual camera, move the independent agent stage, and capture fields into Agent Memory. Follow the virtual acquisition rules `virtual_scanning.md` for coverage, scale and budgets. Use the model catalogue in `main.md`, task guide in `task.md`, and primary model evidence to establish compatibility. The Analysis panel shows run status and exposes the overlay, result and report as soon as the run passes its evidence checks.

## Server-resident analysis
Use the existing `microscope-gpu` OpenSSH alias. MicroWorld provides the browser and restricted MCP tunnel while Codex runs on the Mac. Server workspace, runtime and GPU allocation are discovered from the registered OpenMHS deployment. Read server operations in `server.md#mandatory-remote-preflight` and check connectivity, runtime, storage and allocated GPU state before handling remote artifacts:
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
python3 virtual-viewer/pathology_server.py run tools/pathology_intake.py intake --request runs/planning/CASE/request.json
python3 virtual-viewer/pathology_server.py run tools/pathology_method_gate.py select-method --run-dir runs/planning/CASE --request runs/planning/CASE/request.json --record runs/planning/CASE/selection.json
python3 virtual-viewer/pathology_server.py run tools/pathology_method_gate.py decide-selection --run-dir runs/planning/CASE --decision approve --approval "User approves the proposed selection"
```
Present the label-by-label method and checkpoint review in chat. Continue with the user decisions, checkpoint discovery, and any authorized adaptation described in `harness.md#method-selection-and-checkpoint-discovery` before acquiring model inputs.
After capture, use the configured deployment's viewer data directory (normally `virtual-viewer-data`) and canonical run location. For an ROI:
```sh
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --run-dir runs/virtual_viewer/CASE prepare --data-dir virtual-viewer-data --prompt-id PROMPT --task tissue --organ ORGAN --stain STAIN --input-mpp X Y
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --run-dir runs/virtual_viewer/CASE preflight
python3 virtual-viewer/pathology_server.py run virtual-viewer/pipeline.py --run-dir runs/virtual_viewer/CASE stage
```
The server-local stage verifies files in place. For WSI/tile-bag methods, use `memory_export.py` with the captured bounds and required input MPP, retaining the associated prompt and coverage evidence. For each chosen endpoint, complete the run-readiness and verification sequence in `harness.md#acquisition--run-readiness` in the server run directory, using the same `pathology_server.py run` prefix or a shell on the registered server. Freeze the method plan against the request, route, captured memory and declared model assets. `memory_worker.py` must run with `--analysis-runtime` and the allocated GPU when the selected model requires CUDA. Give it the explicit memory bundle, method run, adapter, model assets and output path. The worker uses Linux Landlock and seccomp to enforce its captured-memory input boundary. Verify the result and worker receipt, collect the portable result through `pipeline.py collect`, complete overlay review and run `pipeline.py verify`. The Analysis panel reads the same server-resident run records and shows only verified result artifacts.
Use the model-specific adapter and weights on the server according to the method gate. Queue long work in an owned tmux session if necessary. The viewer does not launch an arbitrary model automatically when a slide opens. A new pathology request supplies the target endpoint, source and scope.

## Slides on This Mac
The local virtual MCP service supports the same calibrated navigation, capture, memory and run status tools. The capture-only exports use the local viewer environment and data directory. For a source checkout, for example:
```sh
virtual-viewer/.venv/bin/python virtual-viewer/pipeline.py --run-dir virtual-viewer/data/runs/CASE prepare --data-dir virtual-viewer/data --prompt-id PROMPT --task tissue --organ ORGAN --stain STAIN --input-mpp X Y
```
The model worker requires Linux. `pipeline.py stage` supports hash-verified transfer of bounded local capture inputs to the registered server, following the server preflight; model plan, provenance and results must be managed and verified in the server run. For the integrated GPU analysis panel and result publication, use a server-resident slide workspace. Local model execution and automatic synchronization of a completed GPU run back into This Mac are not currently provided.

## Evidence and scope
The worker, capture API and result verification are model-neutral. They do not pre-select a checkpoint, assume a diagnosis, or use the human viewer's unrestricted tiles as model inputs. The agent reports the executed model's supported labels, physical sampling, actual coverage, verified results and limits. For a blocked model route, record the blocker and the next action as prescribed by AGENTS.md.
