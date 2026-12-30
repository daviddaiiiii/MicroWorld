"""Unit tests for the standard-library pathology evidence gate."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
GATE = REPO_ROOT / "pathology_harness" / "scripts" / "pathology_intake.py"
PREFLIGHT = REPO_ROOT / "pathology_harness" / "scripts" / "pathology_setup.py"


class PathologyGateTests(unittest.TestCase):
    def run_gate(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(GATE), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def run_preflight(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(PREFLIGHT), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_init_creates_manifest_and_case_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "run_example"
            result = self.run_gate("init", "--run-dir", str(run_dir))
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((run_dir / "pathology_manifest.json").read_text())
            self.assertEqual(manifest["schema_version"], 2)
            self.assertFalse(manifest["quality_checks"]["focus_passed"])
            self.assertEqual(manifest["acquisition_qc"]["source_kind"], "")
            self.assertEqual(manifest["artifacts"]["preflight"], "preflight.json")
            self.assertTrue((run_dir / "CURRENT_CASE.md").is_file())

    def test_verify_rejects_incomplete_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "run_incomplete"
            self.assertEqual(self.run_gate("init", "--run-dir", str(run_dir)).returncode, 0)
            result = self.run_gate("verify", "--run-dir", str(run_dir))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("focus_passed must be true", result.stderr)
            self.assertIn("actual_output_labels", result.stderr)

    def test_provenance_complete_bundle_still_needs_method_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "run_complete"
            self.assertEqual(self.run_gate("init", "--run-dir", str(run_dir)).returncode, 0)
            manifest_path = run_dir / "pathology_manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["routing"]["task_scale"] = "structure"
            manifest["routing"]["documents_read"] = [
                "pathology_harness/harness.py",
                "pathology_harness/model_catalog.md",
                "pathology_harness/skills/structure/SKILL.md",
            ]
            manifest["quality_checks"] = {
                "focus_passed": True,
                "coverage_passed": True,
                "overlay_qc_passed": True,
            }
            manifest["acquisition_qc"] = {
                "source_kind": "mosaic",
                "focus": {
                    "autofocus_used": True,
                    "independent_reviewed": True,
                    "method": "retained-tile sharpness and visual review",
                    "reviewed_tile_count": 4,
                    "rejected_tile_count": 0,
                    "passed": True,
                },
                "pilot": {
                    "required": True,
                    "identifier": "pilot-2x2",
                    "tile_count": 4,
                    "review": "sharp tiles with no rejected seams",
                    "passed": True,
                },
                "stitch": {
                    "required": True,
                    "method": "retained-tile seam review",
                    "reviewed_tile_count": 4,
                    "passed": True,
                },
            }
            manifest["runtime"]["verified"] = True
            manifest["inference"].update(
                {
                    "completed": True,
                    "model": "example-model",
                    "checkpoint": "example-checkpoint",
                    "training_domain": "example domain",
                    "actual_output_labels": ["example_label"],
                }
            )
            for artifact_name in manifest["artifacts"]:
                if artifact_name == "preflight":
                    continue
                relative_path = f"evidence/{artifact_name}.txt"
                artifact_path = run_dir / relative_path
                artifact_path.parent.mkdir(parents=True, exist_ok=True)
                artifact_path.write_text(artifact_name, encoding="utf-8")
                manifest["artifacts"][artifact_name] = relative_path
            self.assertEqual(self.run_preflight("init", "--run-dir", str(run_dir)).returncode, 0)
            preflight_path = run_dir / "preflight.json"
            preflight = json.loads(preflight_path.read_text())
            preflight.update({"case_state": "COMPLETE", "completed": True})
            preflight["mcp"] = {
                "live_ui_url": "http://microscope.example:5000",
                "effective_url": "http://microscope.example:5000",
                "reachable": True,
                "selected_roi_available": True,
            }
            preflight["runtime"] = {
                "documented_environment": "example-env",
                "executable": "python",
                "imports_passed": True,
                "version": "3.10",
            }
            preflight["checkpoint"] = {
                "path": "checkpoint.pth",
                "sha256": "a" * 64,
                "verified": True,
            }
            preflight["gpu"] = {
                "status": "ready",
                "device": "cuda:2",
                "safe_to_run": True,
                "queue_session": "",
                "launch_condition": "",
            }
            preflight["recovery"] = {"attempts": [], "next_action": "inference complete"}
            preflight_path.write_text(json.dumps(preflight), encoding="utf-8")
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            result = self.run_gate("verify", "--run-dir", str(run_dir))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("run_provenance", result.stderr)

    def test_verify_rejects_autofocus_only_mosaic_qc(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_dir = Path(temporary_directory) / "run_autofocus_only"
            self.assertEqual(self.run_gate("init", "--run-dir", str(run_dir)).returncode, 0)
            manifest_path = run_dir / "pathology_manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["quality_checks"] = {
                "focus_passed": True,
                "coverage_passed": True,
                "overlay_qc_passed": True,
            }
            manifest["acquisition_qc"].update({"source_kind": "mosaic"})
            manifest["acquisition_qc"]["focus"].update(
                {"autofocus_used": True, "passed": True}
            )
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            result = self.run_gate("verify", "--run-dir", str(run_dir))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("independent_reviewed must be true", result.stderr)
            self.assertIn("pilot.passed must be true", result.stderr)
