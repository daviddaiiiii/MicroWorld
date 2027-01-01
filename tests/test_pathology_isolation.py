"""Prior artifacts must stay outside agent-accessible and prediction-input paths."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness" / "scripts"))
import pathology_isolation as isolation


class IsolationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.workspace = self.base / "agent_workspace"
        self.workspace.mkdir()
        self.archive = self.base / "coordinator_archive"

    def test_clean_workspace_passes(self):
        (self.workspace / "roi01.png").write_bytes(b"pixels")
        (self.workspace / "overview.json").write_text("{}")
        result = isolation.check_paths([self.workspace])
        self.assertEqual(result["status"], "CLEAN")
        self.assertEqual(isolation.find_prior_artifacts(self.workspace), [])

    def test_single_default_archive_is_coordinator_owned_and_configurable(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(isolation.ARCHIVE_ENV, None)
            with patch.object(isolation.Path, "home", return_value=self.base / "home"):
                self.assertEqual(isolation.archive_path(), (self.base / "home" / ".microworld" / "prior-artifacts").resolve())
        with patch.dict(os.environ, {isolation.ARCHIVE_ENV: str(self.archive)}):
            self.assertEqual(isolation.archive_path(), self.archive.resolve())
            (self.workspace / "ground_truth.json").write_text("{}")
            dry = isolation.quarantine(self.workspace)
            self.assertEqual(dry["archive"], str(self.archive.resolve()))
            self.assertEqual(dry["status"], "DRY_RUN")
            moved = isolation.quarantine(self.workspace, apply=True)
            self.assertEqual(moved["status"], "QUARANTINED")
            self.assertTrue((self.archive / "ground_truth.json").exists())
            self.assertTrue(isolation.archive_contains(self.archive / "ground_truth.json"))
            self.assertFalse(isolation.archive_contains(self.workspace / "roi01.png"))

    def test_archive_must_stay_outside_the_agent_workspace(self):
        with patch.dict(os.environ, {isolation.ARCHIVE_ENV: str(self.archive)}):
            self.assertTrue(isolation.guard_workspace(self.workspace)["isolated"])
            with self.assertRaisesRegex(ValueError, "outside the agent-accessible workspace"):
                isolation.guard_workspace(self.base)
            self.archive.mkdir()
            with self.assertRaisesRegex(ValueError, "cannot be inside"):
                isolation.guard_workspace(self.archive / "nested")
            with self.assertRaisesRegex(ValueError, "inside the coordinator"):
                isolation.guard_outside_archive(self.archive / "ground_truth.json", "Benchmark input")

    def test_prior_artifacts_are_detected_and_quarantined_outside_workspace(self):
        (self.workspace / "roi01.png").write_bytes(b"pixels")
        (self.workspace / "ground_truth.json").write_text('{"secret": true}')
        (self.workspace / "prior_predictions").mkdir()
        (self.workspace / "prior_predictions/mask.png").write_bytes(b"old mask")
        (self.workspace / "nested").mkdir()
        (self.workspace / "nested" / "annotations.json").write_text("{}")

        with self.assertRaisesRegex(ValueError, "Prior artifacts"):
            isolation.check_paths([self.workspace])
        with self.assertRaisesRegex(ValueError, "outside the agent-accessible workspace"):
            isolation.quarantine(self.workspace, self.workspace / "archive", apply=True)

        dry = isolation.quarantine(self.workspace, self.archive)
        self.assertEqual(dry["status"], "DRY_RUN")
        self.assertTrue((self.workspace / "ground_truth.json").exists())
        self.assertFalse(self.archive.exists())

        moved = isolation.quarantine(self.workspace, self.archive, apply=True)
        self.assertEqual(moved["status"], "QUARANTINED")
        self.assertFalse((self.workspace / "ground_truth.json").exists())
        self.assertFalse((self.workspace / "prior_predictions").exists())
        self.assertFalse((self.workspace / "nested" / "annotations.json").exists())
        self.assertTrue((self.workspace / "roi01.png").exists())
        self.assertEqual((self.archive / "ground_truth.json").read_text(), '{"secret": true}')
        self.assertTrue((self.archive / "prior_predictions/mask.png").exists())
        manifest = json.loads((self.archive / "quarantine_manifest.json").read_text())
        self.assertEqual(len(manifest["moved"]), 3)
        self.assertEqual(isolation.check_paths([self.workspace])["status"], "CLEAN")


if __name__ == "__main__":
    unittest.main()
