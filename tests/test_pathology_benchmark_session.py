"""Test the data boundary and reference release without a hosted model."""
import json
from io import BytesIO
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness"))
from pathology_benchmark import session as benchmark
from pathology_method_gate import GateError, digest, write_new


class BenchmarkSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "study"
        self.plan = {
            "schema_version": 1,
            "query": "Segment this field exactly as requested.",
            "source_digest": "test-slide",
            "model": "gpt-test-snapshot",
            "output_format": "Use slide pixel coordinates.",
            "max_output_tokens": 400,
            "reasoning_effort": "low",
            "views": {"overview": {}, "detail": {}},
            "initial_views": ["overview"],
            "additional_view_budget": 1,
            "runs": {"agent-1": {"arm": "agent_only"}, "agent-2": {"arm": "agent_only"}},
        }
        self.reference = self.base / "target-reference.json"
        self.reference.write_text("SECRET TARGET")
        self.old_prediction = self.base / "previous-output.json"
        self.old_prediction.write_text("SECRET OLD PREDICTION")
        self.view_patch = patch.object(benchmark, "view", side_effect=lambda assets, plan, key: [
            {"type": "input_text", "text": "retained-view-" + key}
        ])
        self.mock_view = self.view_patch.start()
        self.addCleanup(self.view_patch.stop)

    def response(self, response_id="resp-1", output=None):
        if output is None:
            output = [{"type": "message", "content": [{
                "type": "output_text", "text": '{"regions":[]}'}]}]
        return {"id": response_id, "status": "completed", "model": self.plan["model"], "output": output}

    def test_model_receives_no_previous_result_reference_or_filesystem_tool(self):
        benchmark.init(self.root, self.plan)
        call = {"type": "function_call", "call_id": "call-1", "name": "get_view",
                "arguments": '{"id":"detail"}'}
        model = Mock(side_effect=[self.response(output=[call]), self.response("resp-2"),
                                  self.response("resp-3")])
        benchmark.predict(self.root, "agent-1", self.base, model)
        benchmark.predict(self.root, "agent-2", self.base, model)
        first, second, independent = [call.args[0] for call in model.call_args_list]
        self.assertEqual(first["input"][1], {"role": "user", "content": self.plan["query"]})
        self.assertEqual(first["input"], independent["input"])
        self.assertEqual([t["name"] for t in first["tools"]], ["get_view"])
        self.assertEqual(second["tools"], [])
        self.assertIn("retained-view-detail", json.dumps(second))
        for payload in (first, second, independent):
            self.assertFalse(payload["store"])
            self.assertNotIn("previous_response_id", payload)
            serialized = json.dumps(payload)
            for private in ("SECRET TARGET", "SECRET OLD PREDICTION", self.reference.name, self.old_prediction.name):
                self.assertNotIn(private, serialized)
        self.assertEqual(benchmark.read_seal(self.root, "agent-1")["views"], ["overview", "detail"])
        self.assertEqual(benchmark.read_seal(self.root, "agent-2")["views"], ["overview"])

    def test_prior_artifact_views_are_rejected(self):
        plan = {**self.plan, "views": {"ground_truth": {}}, "initial_views": ["ground_truth"],
                "additional_view_budget": 0}
        with self.assertRaisesRegex(ValueError, "Prior artifacts cannot be benchmark inputs"):
            benchmark.init(self.base / "artifact-study", plan)

    def test_rejects_an_attempt_to_open_a_path_or_unlisted_view(self):
        benchmark.init(self.root, self.plan)
        for run, name, request in (("agent-1", "get_view", self.reference.as_posix()),
                                   ("agent-2", "open_file", "detail")):
            with self.subTest(name=name):
                call = {"type": "function_call", "name": name, "call_id": "x",
                        "arguments": json.dumps({"id": request})}
                with self.assertRaisesRegex(GateError, "allowlist|tool is available"):
                    benchmark.predict(self.root, run, self.base, Mock(return_value=self.response(output=[call])))
                self.assertEqual(benchmark.read_seal(self.root, run)["status"], "failed")
        self.assertEqual([call.args[2] for call in self.mock_view.call_args_list], ["overview", "overview"])

    def test_reference_can_be_released_before_any_run_is_sealed(self):
        benchmark.init(self.root, self.plan)
        destination = self.base / "evaluation"
        benchmark.release_reference(self.root, self.reference, destination)
        self.assertEqual((destination / "reference").read_text(), "SECRET TARGET")
        self.assertFalse((destination / "predictions.frozen.json").exists())

    def test_scoring_can_start_while_a_sealed_study_audit_waits_for_runs(self):
        benchmark.init(self.root, self.plan)
        benchmark.predict(self.root, "agent-1", self.base, Mock(return_value=self.response()))
        destination = self.base / "evaluation"
        audit = self.base / "audited-evaluation"
        original = Path.open
        opened = []

        def track(path, *args, **kwargs):
            if path == self.reference:
                opened.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", track):
            with self.assertRaisesRegex(GateError, "Cannot read evidence sealed.json"):
                benchmark.release_reference(self.root, self.reference, audit, verify_sealed_study=True)
            self.assertEqual(opened, [])
            self.assertFalse(audit.exists())
            benchmark.release_reference(self.root, self.reference, destination)
        self.assertEqual(opened, [self.reference])
        self.assertEqual((destination / "reference").read_text(), "SECRET TARGET")
        benchmark.fail(self.root, "agent-2", "Stopped before prediction")
        benchmark.release_reference(self.root, self.reference, audit, verify_sealed_study=True)
        self.assertEqual(set(json.loads((audit / "predictions.frozen.json").read_text())["runs"]),
                         set(self.plan["runs"]))

    def test_full_sees_only_its_own_paired_worker_prediction(self):
        self.plan["runs"] = {"plain-1": {"arm": "plain"}, "plain-2": {"arm": "plain"},
                             "full-1": {"arm": "full", "paired_plain": "plain-1"}}
        self.plan["transport"] = benchmark.CHATGPT
        del self.plan["max_output_tokens"]
        benchmark.init(self.root, self.plan)
        model = Mock(return_value=self.response())
        with self.assertRaisesRegex(GateError, "Cannot read evidence sealed.json"):
            benchmark.predict(self.root, "full-1", self.base, model)
        model.assert_not_called()
        for run in ("plain-1", "plain-2"):
            method = self.base / run
            method.mkdir()
            plan = {"query": self.plan["query"], "source_digest": "test-slide",
                    "harness_revision": benchmark.CURRENT_REVISION,
                    "method_route": {"path": "method_route.jsonl", "sha256": "a" * 64},
                    "benchmark_session": {"design_sha256": digest(self.plan), "run": run}}
            write_new(method / "method_plan.frozen.json",
                      {"plan": plan, "plan_sha256": digest(plan)})
            path = method / "prediction.json"
            write_new(path, {"worker-prediction": run})
            with (
                patch.object(benchmark, "require_benchmark_route", return_value=plan["method_route"]),
                patch.object(benchmark, "verify_result", return_value={
                    "status": "INFERENCE_BOUND", "plan_sha256": digest(plan),
                    "result_sha256": benchmark.filehash(path)}),
                patch.object(benchmark, "require_task_intake", return_value={"region_proposal_required": False}),
            ):
                benchmark.seal_plain(self.root, run, method, benchmark.ref(method, path), {}, None)
        benchmark.predict(self.root, "full-1", self.base, model)
        payload = json.dumps(model.call_args.args[0])
        self.assertIn("plain-1", payload)
        self.assertNotIn("plain-2", payload)

    def test_chatgpt_plan_streams_with_only_the_blinded_view_tool(self):
        self.plan["transport"] = benchmark.CHATGPT
        del self.plan["max_output_tokens"]
        benchmark.init(self.root, self.plan)
        call = {"type": "function_call", "call_id": "call-1", "name": "get_view",
                "namespace": benchmark.VIEW_NAMESPACE, "arguments": '{"id":"detail"}'}
        bodies = [self.response(output=[call]), self.response("resp-2")]
        requests = []

        def open_stream(request, timeout):
            self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
            self.assertEqual(request.get_header("Authorization"), "Bearer signed-in-fixture")
            self.assertEqual(request.get_header("Accept"), "text/event-stream")
            requests.append(json.loads(request.data))
            event = {"type": "response.completed", "response": bodies.pop(0)}
            return BytesIO(b": keepalive\n\n" + b"data: " + json.dumps(event).encode() + b"\n\n")

        with (
            patch.dict(os.environ, {benchmark.CHATGPT_TOKEN: "signed-in-fixture", "OPENAI_API_KEY": "plain-fixture"},
                       clear=True),
            patch.object(benchmark, "urlopen", side_effect=open_stream),
        ):
            benchmark.predict(self.root, "agent-1", self.base)
        first, next_request = requests
        namespace, = first["tools"]
        self.assertEqual(namespace["type"], "namespace")
        self.assertEqual(namespace["name"], benchmark.VIEW_NAMESPACE)
        self.assertEqual([tool["name"] for tool in namespace["tools"]], ["get_view"])
        self.assertEqual(next_request["tools"], [])
        for body in requests:
            self.assertTrue(body["stream"])
            self.assertFalse(body["store"])
            for key in ("max_output_tokens", "previous_response_id", "conversation"):
                self.assertNotIn(key, body)
            payload = json.dumps(body)
            for private in ("signed-in-fixture", "plain-fixture", "SECRET TARGET", "SECRET OLD PREDICTION"):
                self.assertNotIn(private, payload)
        self.assertEqual(benchmark.read_seal(self.root, "agent-1")["response_ids"], ["resp-1", "resp-2"])

    def test_chatgpt_transport_needs_consent_and_never_uses_the_api_key(self):
        self.plan["transport"] = benchmark.CHATGPT
        with self.assertRaisesRegex(GateError, "does not support max_output_tokens"):
            benchmark.init(self.root, self.plan)
        del self.plan["max_output_tokens"]
        benchmark.init(self.root, self.plan)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "plain-fixture"}, clear=True):
            with self.assertRaisesRegex(GateError, "Sign in with ChatGPT"):
                benchmark.predict(self.root, "agent-1", self.base)
        self.assertFalse((self.root / "agent-1").exists())
        with self.assertRaisesRegex(ValueError, "before response.completed"):
            benchmark.completed_stream(BytesIO(b"data: [DONE]\n\n"))

    def test_sign_in_runs_only_the_trusted_prediction_command(self):
        self.plan["transport"] = benchmark.CHATGPT
        del self.plan["max_output_tokens"]
        benchmark.init(self.root, self.plan)
        sdk = self.base / "devkit"
        module = sdk / "packages/local/dist/oauth.js"
        module.parent.mkdir(parents=True)
        module.touch()
        registration = self.base / "registration.json"
        inputs = self.base / "inputs"
        node = self.base / "node"
        process = Mock(returncode=0)
        with (
            patch.dict(os.environ, {benchmark.CHATGPT_TOKEN: "stale-fixture", "CODEX_API_KEY": "cli-fixture"}),
            patch.object(benchmark.subprocess, "run", return_value=process) as run,
        ):
            status = benchmark.main(["predict", "--root", str(self.root), "--run", "agent-1",
                                     "--inputs", str(inputs), "--chatgpt-devkit", str(sdk),
                                     "--chatgpt-registration", str(registration), "--chatgpt-node", str(node)])
        self.assertEqual(status, 0)
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(node.resolve()))
        self.assertTrue(command[1].endswith("/pathology_harness/pathology_benchmark/chatgpt_connect.mjs"))
        self.assertEqual(command[2:5], [str(sdk), str(registration.resolve()), "--"])
        self.assertEqual(command[7:], ["predict", "--root", str(self.root), "--run", "agent-1",
                                       "--inputs", str(inputs)])
        for name in (benchmark.CHATGPT_TOKEN, "CODEX_API_KEY", "OPENAI_API_KEY"):
            self.assertNotIn(name, run.call_args.kwargs["env"])

    def test_sign_in_rejects_registration_in_the_checkout(self):
        self.plan["transport"] = benchmark.CHATGPT
        del self.plan["max_output_tokens"]
        benchmark.init(self.root, self.plan)
        devkit = self.base / "devkit"
        sdk = devkit / "packages/local/dist/oauth.js"
        sdk.parent.mkdir(parents=True)
        sdk.touch()
        args = SimpleNamespace(
            root=self.root, run="agent-1", inputs=self.base / "inputs",
            chatgpt_devkit=devkit, chatgpt_registration=Path(__file__).resolve().parents[1] / "registration.json",
        )
        with self.assertRaisesRegex(GateError, "outside the repository"):
            benchmark.sign_in_and_predict(args)

    def test_modified_predictions_block_the_audit_without_blocking_scoring(self):
        benchmark.init(self.root, self.plan)
        benchmark.predict(self.root, "agent-1", self.base, Mock(return_value=self.response()))
        benchmark.fail(self.root, "agent-2", "Stopped")
        (self.root / "agent-1" / "prediction.json").write_text("{}")
        with self.assertRaisesRegex(GateError, "hash mismatch"):
            benchmark.release_reference(self.root, self.reference, self.base / "audit", verify_sealed_study=True)
        destination = self.base / "evaluation"
        benchmark.release_reference(self.root, self.reference, destination)
        self.assertEqual((destination / "reference").read_text(), "SECRET TARGET")

    def test_full_region_review_must_bind_the_isolated_response(self):
        self.plan["runs"] = {"plain-1": {"arm": "plain"},
                             "full-1": {"arm": "full", "paired_plain": "plain-1"}}
        method_run = self.base / "method"
        method_run.mkdir()
        write_new(method_run / "method_plan.frozen.json", {})
        review = method_run / "region_proposal_full.json"
        write_new(review, {"benchmark_review_sha256": "different response"})
        seals = {
            "plain-1": {"status": "complete", "method_run": str(method_run),
                        "worker_result": {"plain_region_sha256": "frozen plain"}},
            "full-1": {"status": "complete", "prediction": {"sha256": "isolated review"}},
        }
        with patch("pathology_region_proposal.verify", return_value={"plain_sha256": "frozen plain"}) as verify:
            with self.assertRaisesRegex(GateError, "must bind this session"):
                benchmark.verify_full_regions(self.plan, seals, None)
            verify.assert_not_called()
            review.write_text('{"benchmark_review_sha256":"isolated review"}')
            benchmark.verify_full_regions(self.plan, seals, None)
            verify.assert_called_once_with(method_run, {}, None, "full")

    def test_reused_old_outputs_are_rejected(self):
        benchmark.init(self.root, self.plan)
        directory = self.root / "agent-1"
        directory.mkdir()
        write_new(directory / benchmark.SEAL, {
            "run": "agent-1", "arm": "agent_only", "design_sha256": digest(self.plan),
            "status": "failed", "reused_from": "older-run",
        })
        with self.assertRaisesRegex(GateError, "cannot be reused"):
            benchmark.read_seal(self.root, "agent-1")

    def test_cross_study_model_only_binding_is_rejected(self):
        method = self.base / "method"
        method.mkdir()
        plan = {
            "query": self.plan["query"], "source_digest": self.plan["source_digest"],
            "harness_revision": benchmark.CURRENT_REVISION,
            "method_route": {"path": "method_route.jsonl", "sha256": "a" * 64},
            "benchmark_session": {"design_sha256": "different-study", "run": "agent-1"},
        }
        write_new(method / "method_plan.frozen.json", {"plan": plan, "plan_sha256": digest(plan)})
        with self.assertRaisesRegex(GateError, "not bound to this replicate"):
            benchmark._method_for({"plan": self.plan, "sha256": digest(self.plan)}, "agent-1", method)

    def test_benchmark_method_needs_current_harness_and_verified_route(self):
        with self.assertRaisesRegex(GateError, "current harness"):
            benchmark.require_benchmark_route(self.base, {"harness_revision": 1})
        with self.assertRaisesRegex(GateError, "verified method route"):
            benchmark.require_benchmark_route(
                self.base, {"harness_revision": benchmark.CURRENT_REVISION})

    def test_model_only_worker_evidence_must_match_frozen_plan(self):
        method = self.base / "method"
        method.mkdir()
        frozen_plan = {"benchmark_session": {"design_sha256": digest(self.plan), "run": "agent-1"}}
        write_new(method / "method_plan.frozen.json",
                  {"plan": frozen_plan, "plan_sha256": "expected-plan"})
        entry = {
            "arm": "agent_only", "method_run": str(method),
            "worker_result": {"status": "INFERENCE_BOUND", "plan_sha256": "other-plan",
                              "result_sha256": "a" * 64},
        }
        with patch.object(benchmark, "_method_for", return_value=frozen_plan):
            with self.assertRaisesRegex(GateError, "different frozen method plan"):
                benchmark._verify_model_only_seal(
                    self.root, self.plan, digest(self.plan), "agent-1", entry, None)

    def test_sealed_session_transport_and_view_sequence_are_bound(self):
        plan = {**self.plan, "runs": {"full-1": {"arm": "full"}}}
        valid = {"response_ids": ["r1"], "views": ["overview"], "transport": benchmark.API_KEY}
        benchmark._verify_seal_session(plan, "full-1", valid)
        with self.assertRaisesRegex(GateError, "transport differs"):
            benchmark._verify_seal_session(plan, "full-1", {**valid, "transport": benchmark.CHATGPT})
        with self.assertRaisesRegex(GateError, "Invalid sealed view sequence"):
            benchmark._verify_seal_session(plan, "full-1", {**valid, "views": ["detail"]})
        with self.assertRaisesRegex(GateError, "Invalid sealed view sequence"):
            benchmark._verify_seal_session(plan, "full-1", {**valid, "response_ids": ["r1", "r2"]})

    def test_manual_packet_seal_uses_packet_navigation_not_plan_views(self):
        plan = {
            "runs": {"full-1": {"arm": "full"}},
            "model": "test-model", "transport": "codex_packet",
            "codex_packet": {
                "images": {"overview": {}, "detail": {}},
                "initial_views": ["overview"], "additional_view_budget": 1,
            },
        }
        benchmark._verify_seal_session(
            plan, "full-1",
            {"response_ids": ["r1"], "views": ["overview"], "transport": "codex_packet"},
        )


if __name__ == "__main__":
    unittest.main()
