"""Fixture tests for the mandatory pathology recovery preflight."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = REPO_ROOT / "pathology_harness" / "scripts" / "pathology_setup.py"


class PathologyRecoveryTests(unittest.TestCase):
    def run_preflight(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(PREFLIGHT), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def new_preflight(self, run_dir: Path) -> dict:
        self.assertEqual(self.run_preflight("init", "--run-dir", str(run_dir)).returncode, 0)
        return json.loads((run_dir / "preflight.json").read_text())

    def save(self, run_dir: Path, preflight: dict) -> subprocess.CompletedProcess[str]:
        (run_dir / "preflight.json").write_text(json.dumps(preflight), encoding="utf-8")
        return self.run_preflight("verify", "--run-dir", str(run_dir))

    def test_rejects_stale_mcp_hostname(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "stale-mcp"
            preflight = self.new_preflight(run_dir)
            preflight["mcp"].update(
                {
                    "live_ui_url": "http://100.91.130.51:5000",
                    "effective_url": "http://microscope-2.local:5000",
                    "reachable": True,
                    "selected_roi_available": True,
                }
            )
            result = self.save(run_dir, preflight)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("live_ui_url and mcp.effective_url must match", result.stderr)

    def test_accepts_queued_busy_gpu_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "queued-gpu"
            preflight = self.new_preflight(run_dir)
            preflight.update({"case_state": "QUEUED", "completed": False})
            preflight["gpu"].update(
                {
                    "status": "queued",
                    "queue_session": "openmhs_cellvit_case",
                    "launch_condition": "GPU 2 has at least 20 GiB free",
                }
            )
            preflight["recovery"] = {
                "attempts": ["Inspected GPU owner and free memory; did not interrupt it."],
                "next_action": "Run CellViT when the launch condition is met.",
            }
            result = self.save(run_dir, preflight)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_complete_preflight_requires_documented_runtime_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "runtime"
            preflight = self.new_preflight(run_dir)
            preflight.update({"case_state": "READY", "completed": True})
            result = self.save(run_dir, preflight)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("runtime.documented_environment must be a nonempty string", result.stderr)
            self.assertIn("checkpoint.sha256", result.stderr)

    def test_accepts_tsinghua_mirror_provenance_after_direct_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "mirror"
            preflight = self.new_preflight(run_dir)
            preflight["artifact_recovery"] = {
                "direct_failure": "download.pytorch.org returned proxy HTTP 503",
                "canonical_source": "https://pypi.org/project/example-package/",
                "mirror_url": "https://pypi.tuna.tsinghua.edu.cn/simple/example-package/",
                "revision": "example-package==1.2.3",
                "sha256": "b" * 64,
                "destination": "/opt/openmhs-remote/wheels/example-package.whl",
            }
            result = self.save(run_dir, preflight)
            self.assertEqual(result.returncode, 0, result.stderr)
