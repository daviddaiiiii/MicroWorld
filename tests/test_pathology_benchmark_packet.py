"""Verify the image allowlist, viewing budget, and reference holdback."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from PIL.PngImagePlugin import PngInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pathology_benchmark import packet
from pathology_benchmark import session as benchmark
from pathology_method_gate import GateError, filehash


class ManualPacketTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "run"
        self.codex = self.base / "fake-codex"
        self.codex.write_text("synthetic executable")
        self.codex.chmod(0o700)
        private = self.base / "holdout"
        private.mkdir()
        self.reference = private / "reference.json"
        self.reference.write_text('{"private":true}')
        images = {}
        for name in ("overview", "detail"):
            path = self.base / f"{name}.png"
            metadata = PngInfo()
            metadata.add_text("hidden", "private PNG metadata")
            Image.new("RGB", (10, 5), (5, 80, 100)).save(path, pnginfo=metadata)
            images[name] = {"path": path.name, "sha256": filehash(path)}
        self.plan = {"schema_version": 1, "query": "Original benchmark prompt.", "model": "test-model",
                     "output_format": "Return regions.", "source_digest": "slide",
                     "runs": {"agent-1": {"arm": "agent_only"}, "agent-2": {"arm": "agent_only"}},
                     "agent_only_packet": {"codex_version": "codex-cli 0.174.0", "codex_sha256": filehash(self.codex),
                                           "images": images, "initial_views": ["overview"],
                                           "additional_view_budget": 1, "reasoning_effort": "high",
                                           "protected_paths": [str(private)]}}
        benchmark.init(self.root, self.plan)

    def predict(self, run, execute):
        with (
            patch.object(packet.platform, "system", return_value="Darwin"),
            patch.object(packet.subprocess, "run", return_value=Mock(stdout="codex-cli 0.174.0\n")),
        ):
            packet.predict(self.root, run, self.base, self.codex, execute)

    def test_only_frozen_images_are_staged_and_metadata_is_removed(self):
        seen = []

        def execute(codex, sandbox, directory, plan, images, metadata, remaining, budget):
            seen.append([image.stem for image in images])
            for image in images:
                with Image.open(image) as sanitized:
                    self.assertNotIn("hidden", sanitized.info)
            self.assertFalse((directory / self.reference.name).exists())
            self.assertIn(str(self.reference.parent), (directory / "isolation.sb").read_text())
            if len(seen) == 1:
                self.assertEqual(remaining, ["detail"])
                return "fresh-thread-1", {"view": "detail"}
            self.assertEqual(budget, 0)
            return "fresh-thread-2", {"prediction": {"regions": []}}

        self.predict("agent-1", execute)
        self.assertEqual(seen, [["overview"], ["overview", "detail"]])
        value = benchmark.read_seal(self.root, "agent-1")
        self.assertEqual(value["transport"], "codex_packet")
        self.assertEqual(value["views"], ["overview", "detail"])

    def test_unlisted_or_repeated_view_request_never_runs(self):
        execute = Mock(return_value=("fresh-thread-1", {"view": str(self.reference)}))
        with self.assertRaisesRegex(GateError, "outside the frozen image list"):
            self.predict("agent-1", execute)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(benchmark.read_seal(self.root, "agent-1")["status"], "failed")

    def test_withheld_location_cannot_be_declared_as_an_image(self):
        with patch.object(packet, "receipt") as receipt:
            with self.assertRaisesRegex(GateError, "withheld location"):
                packet.stage_image(self.base, {"path": "holdout/reference.json", "sha256": "anything"},
                                   self.base / "delivered.png", [self.reference.parent])
            receipt.assert_not_called()

    def test_grouped_runner_protects_the_entire_checkout(self):
        repository = Path(__file__).resolve().parents[1]
        with patch.object(packet.Path, "home", return_value=self.base / "operator"):
            self.assertIn(repository, packet.protected_paths(self.plan["agent_only_packet"]))

    def test_reference_release_requires_a_protected_path_with_other_runs_open(self):
        self.predict("agent-1", Mock(return_value=("fresh-thread-1", {"prediction": {"regions": []}})))
        destination = self.base / "score"
        extra = self.base / "unprotected.json"
        with self.assertRaisesRegex(GateError, "location was not protected"):
            benchmark.release_reference(self.root, extra, destination)
        benchmark.release_reference(self.root, self.reference, destination)
        self.assertEqual((destination / "reference").read_bytes(), self.reference.read_bytes())

    def test_packet_mode_cannot_route_agent_only_through_hosted_transport(self):
        with self.assertRaisesRegex(GateError, "must use predict --codex-executable"):
            benchmark.predict(self.root, "agent-1", self.base, Mock())

    def test_codex_tool_events_are_rejected_even_if_the_turn_succeeds(self):
        events = [{"type": "thread.started", "thread_id": "new"}, {"type": "turn.started"},
                  {"type": "item.completed", "item": {"type": "command_execution"}},
                  {"type": "turn.completed"}]
        with self.assertRaisesRegex(GateError, "tool or unexpected output item"):
            packet.parse_events(map(json.dumps, events))


if __name__ == "__main__":
    unittest.main()
