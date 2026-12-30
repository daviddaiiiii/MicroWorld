# MicroWorld Virtual Viewer
The virtual viewer is a hardware-independent workspace for importing digital slides, navigating image pyramids, marking regions, and capturing calibrated fields into Agent Memory. The macOS application embeds this workspace directly in its existing SwiftUI interface, using the same MicroWorld theme as its other browser surfaces.

## Start locally
In the built macOS application, select **Virtual Slides** in the workspace sidebar. The local viewer starts automatically using the packaged runtime, or reuses an already-running viewer for the same workspace. **Open in Browser** opens the same slide library in a browser. If MicroWorld starts its own viewer process, the app stops that process when it quits.
To run the viewer independently of the desktop application, use the launcher from the MicroWorld folder:
```sh
./script/start_virtual_viewer.sh
```
The first run installs the pinned Python and JavaScript dependencies. Python 3.10 or newer and Node.js with npm are required. Open [the viewer](http://127.0.0.1:18767/) in a browser, including the ChatGPT side panel. On macOS, `Open Virtual Viewer.command` also opens the URL in your default browser. Press Control-C in the launcher's terminal to stop the service.
The human interface is on port 18767 and the restricted agent API is on 18768. The GPU server connection reserves ports 18769–18771 for private browser, agent and verified-results forwards. Both bind to loopback and share one slide workspace. An alternate pair can be selected by setting `MICROWORLD_VIRTUAL_PORT` before launching. Keep the browser and agent ports separate.
Select **Add slide** to import a single-file OpenSlide-compatible whole-slide image, JPEG, or PNG. Slide data, ROI history and captures remain on this computer under the ignored `virtual-viewer/data/` directory, or the directory selected with `MICROWORLD_VIRTUAL_DATA`. Imports preserve a source digest, image scale metadata and supplied provenance.

## GPU server slides
In **Virtual Slides**, choose **GPU server** in the **Slide storage** control. The viewer checks the existing `microscope-gpu` OpenSSH alias and its registered OpenMHS deployment at `~/.config/openmhs/viewer.json`. It establishes private forwards to the server's human viewer and restricted agent services, and reconnects if the connection is interrupted. SSH authentication and host verification use the existing local OpenSSH configuration.
Once connected, select **Add slide → Choose from server** and browse the server's configured storage locations. Files are indexed on the GPU server and display tiles are streamed through the private connection. The server retains the original WSI, captures, selections and analysis records. The MicroWorld local library remains independent. Use **Disconnect** to stop MicroWorld's private SSH connection.
The GPU server workspace can also be opened directly in the ChatGPT side panel at [http://127.0.0.1:18767/?storage=server](http://127.0.0.1:18767/?storage=server). MicroWorld uses ports 18769 and 18770 for its private SSH forwards, separate from the existing OpenMHS launcher. The same four-port block moves together when `MICROWORLD_VIRTUAL_PORT` is configured. An unavailable server is reported in the slide library and can be retried without changing the local workspace.

## Agent and analysis boundary
The human interface exposes display tiles and source previews. The agent endpoint only exposes selection geometry, captured memory, and the calibrated virtual camera controls. A move reveals geometry until a field has been captured. The agent cannot obtain raw source tiles from its endpoint.
The included `mcp_server.py` is the virtual-only MCP bridge. MicroWorld registers `microworld_virtual_local` and `microworld_virtual_server` in the project. Each bridge is pinned to its storage and verifies its identity with `get_viewer_health`. Open an agent from the selected Virtual Slides workspace or configure the project using `python3 Runtime/virtual_agent.py "$PWD" configure` from the checkout root. Load `../pathology_harness/harness.py` and follow the MicroWorld pathology guide in `../pathology_harness/microworld.md` for intake, model selection, captured-memory export, GPU execution and verified result publication. A source-scale record is required for calibrated captures when the slide does not provide MPP.

## Verification
With the viewer dependencies installed, run the synthetic regression tests from this directory:
```sh
.venv/bin/python -m unittest test_viewer test_memory test_server_workspace
node --check static/app.js
node --check static/memory.js
node test_status_browser.cjs
node test_memory_browser.cjs
node test_server_browser.cjs
```
The browser checks use isolated synthetic workspaces. See the root `NOTICE.md` for the viewer's OpenMHS origin.
