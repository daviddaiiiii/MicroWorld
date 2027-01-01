"""Verify the image allowlist, viewing budget, and reference holdback."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from PIL.PngImagePlugin import PngInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness"))
from pathology_benchmark import packet
from pathology_benchmark import session as benchmark
from pathology_method_gate import GateError, filehash


class ManualPacketTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "run"
        self.assets = self.base / "inputs"
        self.assets.mkdir()
        self.codex = self.base / "fake-codex"
        self.codex.write_text("synthetic executable")
        self.codex.chmod(0o700)
        private = self.base / "holdout"
        private.mkdir()
        self.reference = private / "reference.json"
        self.reference.write_text('{"private":true}')
        images = {}
        for name in ("overview", "detail"):
            path = self.assets / f"{name}.png"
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
            packet.predict(self.root, run, self.assets, self.codex, execute)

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

    def test_canonical_prior_artifact_archive_is_always_protected(self):
        archive = self.base / "coordinator_archive"
        with patch.dict(os.environ, {"MICROWORLD_PRIOR_ARTIFACT_ARCHIVE": str(archive)}):
            paths = packet.protected_paths(self.plan["agent_only_packet"])
            self.assertIn(archive.resolve(), paths)
            profile = packet.sandbox_profile(paths)
            self.assertIn(f'(deny file-read* file-write* (subpath {json.dumps(str(archive.resolve()))}))', profile)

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


class FullCodexPacketTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "study"
        self.assets = self.base / "inputs"
        self.assets.mkdir()
        self.reference = self.base / "reference.json"
        self.reference.write_text('{"private_target":true}')
        self.codex = self.base / "fake-codex"
        self.codex.write_text("synthetic CLI")
        self.codex.chmod(0o700)
        views = {}
        for key in ("overview", "detail"):
            image = self.assets / f"{key}.png"
            Image.new("RGB", (10, 5), (5, 80, 100)).save(image)
            identity = {"slide_sha256": "slide", "session_id": "capture-session", "source_mpp": [.5, .5]}
            item = {**identity, "bounds_level0": [0, 0, 10, 5], "output_size": [10, 5]}
            capture = {**item, "id": key, "objective": 20, "profile_id": "virtual-camera-v1",
                       "effective_mpp": [.5, .5], "image_file": image.name, "image_sha256": filehash(image)}
            memory = self.assets / f"{key}.json"
            benchmark.write_new(memory, {**item, "output_mpp": [.5, .5], "input_file": image.name,
                                         "input_sha256": filehash(image), "captures": [capture]})
            views[key] = benchmark.ref(self.assets, memory)
        self.plan = {"schema_version": 1, "query": "Review the frozen region mask.", "source_digest": "slide",
                     "model": "test-model", "output_format": "Return regions.", "transport": "codex_packet",
                     "views": views, "initial_views": ["overview"], "additional_view_budget": 1,
                     "runs": {"agent-1": {"arm": "agent_only"}, "mo-1": {"arm": "model_only"},
                              "mo-2": {"arm": "model_only"}, "full-1": {"arm": "full", "paired_model_only": "mo-1"}},
                     "codex_packet": {"codex_version": "codex-cli test", "codex_sha256": filehash(self.codex),
                                      "reasoning_effort": "high", "protected_paths": [str(self.reference)]}}
        benchmark.init(self.root, self.plan)
        route_patch = patch.object(benchmark, "require_benchmark_route",
                                   return_value={"path": "method_route.jsonl", "sha256": "a" * 64})
        route_patch.start()
        self.addCleanup(route_patch.stop)

    def seal_model_only(self, run):
        method = self.base / f"method-{run}"
        method.mkdir()
        plan = {"benchmark_session": {
            "design_sha256": benchmark.digest(self.plan), "run": run}, "query": self.plan["query"],
            "source_digest": self.plan["source_digest"],
            "harness_revision": benchmark.CURRENT_REVISION,
            "method_route": {"path": "method_route.jsonl", "sha256": "a" * 64}}
        benchmark.write_new(method / "method_plan.frozen.json",
                            {"plan": plan, "plan_sha256": benchmark.digest(plan)})
        result = method / "result.json"
        benchmark.write_new(result, {"worker-prediction": run})
        prediction_ref = method / "prediction_ref.json"
        worker_ref = method / "worker_ref.json"
        benchmark.write_new(prediction_ref, benchmark.ref(method, result))
        benchmark.write_new(worker_ref, {})
        with (patch.object(benchmark, "require_benchmark_route", return_value=plan["method_route"]),
              patch.object(benchmark, "verify_result", return_value={
                  "status": "INFERENCE_BOUND", "plan_sha256": benchmark.digest(plan),
                  "result_sha256": benchmark.filehash(result)}),
              patch.object(benchmark, "require_task_intake", return_value={"region_proposal_required": False})):
            self.assertEqual(benchmark.main([
                "seal-model-only", "--root", str(self.root), "--run", run,
                "--method-run", str(method), "--prediction-ref", str(prediction_ref),
                "--worker-ref", str(worker_ref),
            ]), 0)
        return method

    def predict(self, run, execute, *, logged_in=True):
        version = Mock(stdout="codex-cli test\n")
        login = Mock(returncode=0 if logged_in else 1, stdout="Logged in using ChatGPT" if logged_in else "", stderr="")
        with (patch.object(packet.platform, "system", return_value="Darwin"),
              patch.object(packet.subprocess, "run", side_effect=[version, login])):
            packet.predict(self.root, run, self.assets, self.codex, execute)

    def test_full_requires_verified_pair_and_reads_only_its_prediction(self):
        execute = Mock()
        with self.assertRaisesRegex(GateError, "Cannot read evidence sealed.json"):
            self.predict("full-1", execute)
        execute.assert_not_called()
        method = self.seal_model_only("mo-1")
        self.seal_model_only("mo-2")

        def execute(codex, sandbox, directory, plan, images, metadata, remaining, budget):
            self.assertEqual(json.loads(plan["paired_plain_prediction"]), {"worker-prediction": "mo-1"})
            self.assertNotIn("mo-2", json.dumps(plan))
            self.assertEqual(metadata[0]["mpp"], [.5, .5])
            self.assertIn(str(method), (directory / "isolation.sb").read_text())
            self.assertIn(str(self.root), (directory / "isolation.sb").read_text())
            self.assertEqual([image.stem for image in images], ["overview"] if budget else ["overview", "detail"])
            return ("fresh-full-1", {"view": "detail"}) if budget else ("fresh-full-2", {"prediction": {"regions": []}})

        self.predict("full-1", execute)
        seal = benchmark.read_seal(self.root, "full-1")
        baseline = benchmark.read_seal(self.root, "mo-1")
        self.assertEqual(seal["paired_plain_sha256"], baseline["prediction"]["sha256"])
        self.assertEqual(seal["paired_plain_seal_sha256"], filehash(self.root / "mo-1" / benchmark.SEAL))
        self.assertEqual(seal["transport"], "codex_packet")
        self.assertEqual(seal["views"], ["overview", "detail"])
        agent = Mock(return_value=("fresh-agent", {"prediction": {"regions": []}}))
        self.predict("agent-1", agent)
        self.assertNotIn("paired_plain_prediction", agent.call_args.args[3])
        benchmark.verify_study_snapshot(self.root, self.plan, benchmark.digest(self.plan), None)
        seal["paired_plain_sha256"] = "different-prediction"
        (self.root / "full-1" / benchmark.SEAL).write_text(json.dumps(seal))
        with self.assertRaisesRegex(GateError, "does not bind its verified paired Model-Only"):
            benchmark.verify_study_snapshot(self.root, self.plan, benchmark.digest(self.plan), None)

    def test_signed_out_cli_stops_before_prediction_and_no_hosted_fallback(self):
        self.seal_model_only("mo-1")
        self.seal_model_only("mo-2")
        execute = Mock()
        with self.assertRaisesRegex(GateError, "local Codex CLI needs its existing ChatGPT sign-in"):
            self.predict("full-1", execute, logged_in=False)
        execute.assert_not_called()
        self.assertFalse((self.root / "full-1").exists())
        with self.assertRaisesRegex(GateError, "must use predict --codex-executable"):
            benchmark.predict(self.root, "full-1", self.assets, Mock())

    def test_cli_dispatches_full_to_installed_codex_without_oauth(self):
        args = ["predict", "--root", str(self.root), "--run", "full-1", "--inputs", str(self.assets)]
        with (patch.object(benchmark.shutil, "which", return_value=str(self.codex)),
              patch.object(packet, "predict") as run, patch.object(benchmark, "sign_in_and_predict") as oauth):
            self.assertEqual(benchmark.main(args), 0)
            run.assert_called_once_with(self.root, "full-1", self.assets, self.codex)
            oauth.assert_not_called()
            self.assertEqual(benchmark.main([*args, "--chatgpt-devkit", str(self.base / "devkit")]), 1)
            self.assertEqual(run.call_count, 1)
            oauth.assert_not_called()

    def test_open_packet_runs_require_protected_evaluation_destination(self):
        with self.assertRaisesRegex(GateError, "evaluation destination protected"):
            benchmark.release_reference(self.root, self.reference, self.base / "unprotected-evaluation")
        self.assertFalse((self.base / "unprotected-evaluation").exists())

    def test_modified_retained_view_is_rejected_before_model_call(self):
        self.seal_model_only("mo-1")
        (self.assets / "overview.png").write_bytes(b"changed image")
        execute = Mock()
        with self.assertRaisesRegex(ValueError, "Captured pixels changed"):
            self.predict("full-1", execute)
        execute.assert_not_called()
        self.assertEqual(benchmark.read_seal(self.root, "full-1")["status"], "failed")

    def test_manual_full_packet_uses_the_same_verified_pair(self):
        root = self.base / "manual-study"
        config = {**self.plan["codex_packet"], "images": {"overview": benchmark.ref(self.assets, self.assets / "overview.png")},
                  "initial_views": ["overview"], "additional_view_budget": 0}
        self.plan = {key: value for key, value in self.plan.items() if key not in ("views", "initial_views", "additional_view_budget")}
        self.plan["codex_packet"] = config
        self.root = root
        benchmark.init(self.root, self.plan)
        self.seal_model_only("mo-1")
        execute = Mock(return_value=("manual-full", {"prediction": {"regions": []}}))
        self.predict("full-1", execute)
        self.assertEqual(json.loads(execute.call_args.args[3]["paired_plain_prediction"]), {"worker-prediction": "mo-1"})
        self.assertEqual(benchmark.read_seal(self.root, "full-1")["views"], ["overview"])

    def test_codex_invocation_contains_pair_as_data_and_disables_tools(self):
        execution_plan = {"model": "model", "query": "Original task", "output_format": "JSON",
                          "codex_packet": self.plan["codex_packet"],
                          "paired_plain_prediction": '{"mask":"paired"}'}
        events = [dict(type="thread.started", thread_id="fresh"), dict(type="turn.started"),
                  dict(type="item.completed", item={"type": "agent_message", "text": '{"prediction":{}}'}),
                  dict(type="turn.completed")]
        result = Mock(returncode=0, stdout="\n".join(map(json.dumps, events)), stderr="")
        with patch.object(packet.subprocess, "run", return_value=result) as run:
            packet.run_codex(self.codex, "sandbox", self.base, execution_plan, [], [], [], 0)
        command, = run.call_args.args
        self.assertIn("--ephemeral", command)
        self.assertIn("--ignore-user-config", command)
        self.assertIn('mcp_servers={}', command)
        self.assertIn('web_search="disabled"', command)
        self.assertIn("Frozen Model-Only prediction for this pair", run.call_args.kwargs["input"])
        self.assertIn('{"mask":"paired"}', run.call_args.kwargs["input"])
        self.assertNotIn('{"mask":"paired"}', " ".join(command))
        self.assertIsNone(run.call_args.kwargs["timeout"])


if __name__ == "__main__":
    unittest.main()
