# Remote Server Operations

Codex runs on the Mac and reaches the registered server through the
`microscope-gpu` OpenSSH alias. Keep host mapping in the Mac's SSH configuration.
Keep deployment paths, GPU assignments, and artifact inventories in private
configuration or run records outside Git.

## Mandatory remote preflight

1. From the MicroWorld checkout, run
   `python3 virtual-viewer/pathology_server.py preflight`. Check the registered
   workspace, available storage, viewer health, and analysis runtime imports.
   Verify CUDA when the selected method requires it.
2. Check GPU and process state with `nvidia-smi`, `ps -ef`, and `tmux ls`. Use only
   the allocated GPUs and leave other jobs under their owners' control. If
   capacity is temporarily unavailable, record the queue state and run owned
   long-running work in a named tmux session when capacity is available.
3. Before inspecting checkpoint or model inventories, complete independent
   method selection and open the checkpoint discovery stage in the
   [method gate](harness.md#method-selection-and-checkpoint-discovery). Check
   the registered runtime and existing caches before installing dependencies
   or downloading assets. Verify that any mirror serves the canonical artifact
   under its original access conditions.
4. Record readiness and run provenance as described in the
   [harness guide](harness.md#acquisition--run-readiness).

## Safe first checks when something looks wrong

- Check whether OpenSSH resolves `microscope-gpu` and whether the current
  network can reach the server. Confirm viewer health before considering a
  restart, and restart only services you own.
- Use the run's manifest, progress record, and logs to distinguish active,
  completed, and partial work. Preserve partial transfers and prior artifacts
  until a replacement has been verified.
- If a slide record opens but its tiles fail after a workspace move, check the
  source path. Verify the candidate's digest, size, and dimensions before
  repointing the record, then verify the DZI descriptor and a tile.

## Virtual viewer service

MicroWorld connects to the registered OpenMHS viewer for slide navigation and
capture. On the server, register the deployment at
`~/.config/openmhs/viewer.json`. Set `execution_mode` to `server` and configure
`server_workspace`, `analysis_python`, `storage_path`, and `gpu_ids` using
the server's private deployment values. Add `additional_storage_roots` there
if the slide picker needs access to other approved locations.

Keep the server viewer and restricted agent service bound to loopback.
MicroWorld uses private SSH forwards for the browser, agent, and results
services. Follow the [MicroWorld integration guide](microworld.md#server-resident-analysis)
to install the workflow release and start the read-only results service.
Keep verified server runs in the registered workspace's `runs/virtual_viewer`
directory so the Analysis panel can find them.
