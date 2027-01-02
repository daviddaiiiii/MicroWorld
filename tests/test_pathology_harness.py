"""Synthetic tests for the agent tree, catalog and blinded coordinator."""
import json
import os
import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from PIL.PngImagePlugin import PngInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pathology_harness" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pathology_harness"))
import benchmark_sessions as benchmark
import benchmark_bridge
import build_catalog
import harness
from pathology_intake import routing_errors
from pathology_method_gate import filehash, write_new
from skills import required_documents


class HarnessTests(unittest.TestCase):
    def test_route_by_endpoint_and_source(self):
        tree = harness.route("Benchmark virtual whole-slide nuclear segmentation")
        self.assertEqual(tree["skills"], ("cell",))
        self.assertTrue(tree["benchmark"])
        self.assertIn("pathology_harness/virtual_scanning.md", tree["files"])
        self.assertIn("pathology_harness/benchmark_sessions.py", tree["files"])
        self.assertTrue(all((ROOT / path).is_file() for path in tree["files"]))
        guide = harness.instructions(tree)
        self.assertIn("verify-result", guide)
        self.assertIn("Cell and Nuclear Tasks", guide)
        self.assertNotIn("Whole-Slide Tasks", guide)
        self.assertNotIn("Whole-Slide Tasks", harness.instructions(harness.route("physical gland masks")))
        self.assertEqual(harness.route("physical or virtual slide")["source"], None)
        self.assertEqual(harness.route("virtual gland segmentation and slide classification")["skills"],
                         ("structure", "wsi"))

    def test_hard_stop_rules_are_emitted_and_persisted(self):
        guide = harness.instructions(harness.route("Benchmark virtual whole-slide gland segmentation"))
        agents = (ROOT / "AGENTS.md").read_text()
        for text in (guide, agents):
            self.assertIn("Harness Compliance", text)
            self.assertIn("Never touch ground truth before prediction freeze", text)
            self.assertIn("Ambiguous approval is not approval", text)
            self.assertIn("A missing resource is a stop-and-report blocker", text)
            self.assertIn("No harness edits during a specimen run", text)
            self.assertIn("No ad-hoc replacement workflows", text)
        self.assertIn("pathology_harness/benchmark_prompts.md", guide)
        self.assertIn("pathology_isolation.py", guide)
        self.assertIn("MODE: BENCHMARK — prediction is input-only; prior artifacts, references, and scoring files are protected.",
                      guide)
        self.assertNotIn("MODE: BENCHMARK", harness.instructions(harness.route("virtual gland segmentation")))
        self.assertTrue((ROOT / "pathology_harness/benchmark_prompts.md").is_file())
        self.assertIn("Prompt 1 — Prediction workflow", (ROOT / "pathology_harness/benchmark_prompts.md").read_text())
        prompts = (ROOT / "pathology_harness/benchmark_prompts.md").read_text()
        self.assertIn("MODE: BENCHMARK — prediction is input-only; prior artifacts, references, and scoring files are protected.",
                      prompts)
        self.assertIn("report the sealed study root path", prompts)
        self.assertIn("report the sealed study root", guide)
        self.assertIn("inference_assets", guide)
        self.assertIn("predict-agent", prompts)
        self.assertIn("Prompt 1B — Agent-Only session", prompts)
        self.assertIn("Local paths: do not read, list, or search evaluation annotation", prompts)
        self.assertNotIn("allowed paths are", prompts)
        self.assertNotIn("Training-fold labels inside INPUT_DIRECTORY", prompts)
        self.assertNotIn("Use only the allowed unmarked images/views in INPUT_DIRECTORY", prompts)
        self.assertIn("Direct-dataset benchmarks", prompts)
        self.assertIn("prediction-safe training fold", prompts)
        self.assertIn("evaluation annotation directory is separate and denied", prompts)
        self.assertNotIn("do not reference local directories beyond", prompts)
        self.assertIn("separate fresh session", prompts)

    def test_required_documents_include_each_skill_and_source(self):
        scales = ["structure", "cell", "wsi"]
        docs = required_documents(scales, virtual=True, benchmark=True)
        route = {"task_scale": "structure", "task_scales": scales, "benchmark": True,
                 "documents_read": sorted(docs)}
        self.assertFalse(routing_errors(route, virtual=True))
        for path in docs:
            with self.subTest(path=path):
                self.assertTrue(routing_errors({**route, "documents_read": sorted(docs - {path})}, virtual=True))
        legacy = {"documents_read": ["pathology/main.md", "pathology/task.md"]}
        self.assertTrue(routing_errors(legacy))
        self.assertFalse(routing_errors(legacy, legacy=True))

    def test_tissue_is_a_description_not_a_task_scale(self):
        self.assertEqual(harness.route("Segment tissue compartments")["skills"], ("structure",))
        self.assertEqual(harness.route("Classify the whole slide of breast tissue")["skills"], ("wsi",))
        self.assertEqual(harness.route("Count nuclei in breast tissue")["skills"], ("cell",))
        with self.assertRaises(ValueError):
            harness.route("Segment tissue", tasks=["tissue"])
        old = {"task_scale": "tissue", "documents_read": sorted(required_documents(["structure"]))}
        self.assertTrue(routing_errors(old))
        self.assertFalse(routing_errors(old, legacy=True))
        self.assertEqual(old["task_scale"], "tissue")

    def test_catalog_rebuild_and_search(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            db = directory / "catalog.sqlite"
            self.assertEqual(build_catalog.build(db), 8)
            results = build_catalog.search(db, "breast DCIS contours")
            self.assertEqual(results[0]["name"], "UNMaSk DCIS")
            record = {**results[0], "name": "Synthetic", "schema": {"columns": ["specimen_id", "grade"]}}
            write_new(directory / "example.json", [record])
            self.assertEqual(build_catalog.build(db, directory), 1)
            self.assertEqual(build_catalog.search(db, "grade specimen_id"), [record])
            write_new(directory / "duplicate.json", [record])
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                build_catalog.build(db, directory)
            self.assertEqual(build_catalog.search(db, "grade"), [record])

    def test_catalog_acquisition_check_and_fetch(self):
        files = {"data/a.txt": b"alpha", "data/sub/b.bin": b"beta"}
        tree = {path: {"size": len(data), "sha": build_catalog._git_blob_sha(data)}
                for path, data in files.items()}
        record = {"name": "Synthetic", "acquisition": {
            "kind": "github-tree", "provider": "GitHub", "repo": "example/data",
            "commit": "a" * 40, "destination": "dataset/repo", "paths": ["data/"]}}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(build_catalog, "_github_tree", return_value=tree):
            report = build_catalog.check_or_fetch(record, folder)
            self.assertFalse(report["verified"])
            self.assertEqual(report["expected_files"], 2)
            self.assertEqual(report["missing"], sorted(files))
            self.assertEqual(report["failed"], [])
            root = Path(folder) / "dataset" / "repo"
            (root / "data").mkdir(parents=True)
            (root / "data/a.txt").write_bytes(files["data/a.txt"])
            (root / "data/sub").mkdir()
            (root / "data/sub/b.bin").write_bytes(b"corrupt")
            report = build_catalog.check_or_fetch(record, folder)
            self.assertEqual(report["verified_files"], 1)
            self.assertEqual(report["missing"], ["data/sub/b.bin"])
            downloaded = []
            def download(repo, commit, item, destination):
                downloaded.append((repo, commit, item["path"]))
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(files[item["path"]])
                return item["size"]
            with patch.object(build_catalog, "_download_github_file", side_effect=download):
                report = build_catalog.check_or_fetch(record, folder, fetch=True)
            self.assertTrue(report["verified"])
            self.assertEqual(report["verified_files"], 2)
            self.assertEqual(report["downloaded_files"], 1)
            self.assertEqual(downloaded, [("example/data", "a" * 40, "data/sub/b.bin")])
            self.assertEqual((root / "data/sub/b.bin").read_bytes(), files["data/sub/b.bin"])
            self.assertEqual((root / "data/a.txt").read_bytes(), files["data/a.txt"])

    def test_catalog_acquisition_rejects_unsafe_recipes(self):
        base = {"name": "Synthetic", "schema": {"unit": "tiles"}, "source": "s", "access": "a",
                "license": "l", "split_notes": "n", "description": "d", "tissue": "breast",
                "stain": "H&E", "acquisition": {
                    "kind": "github-tree", "provider": "GitHub", "repo": "example/data",
                    "commit": "a" * 40, "destination": "dataset/repo", "paths": ["data/"]}}
        for change in ({"commit": "main"}, {"destination": "../escape"},
                       {"paths": []}, {"kind": "archive"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_catalog._validate_acquisition({**base, "acquisition": {
                    **base["acquisition"], **change}})


class BlindedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "study"
        self.assets = self.base / "inputs"
        self.assets.mkdir()
        self.status = {"snapshot": {"provider": "test-provider", "model": "selected-model"}}
        self.request = dict(schema_version=1, query="Classify nuclei", source_kind="virtual_slide",
                            source_digest="synthetic", task_type="assessment", required_labels=["tumor"])
        self.plan = dict(request=self.request, task_scales=["cell"], output_format="Return object IDs.",
                         runs=["first", "second"], initial_views=["start"], additional_view_budget=1,
                         views={key: self.view(key) for key in ("start", "detail")})
        self.digest = benchmark.init(self.root, self.plan, self.status)
        route_patch = patch.object(benchmark, "require_method_route",
                                   return_value={"path": "method_route.jsonl", "sha256": "a" * 64})
        route_patch.start()
        self.addCleanup(route_patch.stop)
        self.methods = {run: self.method(run) for run in self.plan["runs"]}
        self.registry = self.base / "registry.jsonl"
        self.registry.touch()

    def ref(self, path):
        return {"path": path.name, "sha256": filehash(path)}

    def view(self, key):
        path = self.assets / (key + ".png")
        info = PngInfo()
        info.add_text("private", "private PNG metadata")
        Image.new("RGB", (2, 2), "white").save(path, pnginfo=info)
        geometry = dict(slide_sha256="synthetic", session_id="session", bounds_level0=[0, 0, 2, 2],
                        source_mpp=[1, 1], output_size=[2, 2])
        capture = dict(geometry, id=key, objective=10, profile_id="virtual-camera-v1",
                       effective_mpp=[1, 1], image_file=path.name, image_sha256=filehash(path))
        record = self.assets / (key + ".json")
        write_new(record, dict(geometry, output_mpp=[1, 1], captures=[capture],
                               input_file=path.name, input_sha256=filehash(path)))
        return self.ref(record)

    def method(self, run):
        folder = self.base / run
        folder.mkdir()
        write_new(folder / "request.json", self.request)
        write_new(folder / "method_plan.frozen.json", {"plan": {
            "benchmark_session": {"design_sha256": self.digest, "run": run},
            "harness_revision": benchmark.CURRENT_REVISION,
            "method_route": {"path": "method_route.jsonl", "sha256": "a" * 64},
            "query": self.request["query"], "source_digest": "synthetic",
            "task_intake": self.ref(folder / "request.json"), "inference_adapter": {"path": "adapter.py"},
            "inference_model": {"path": "weights.pt"}}})
        write_new(folder / "result.json", {"objects": [1]})
        write_new(folder / "memory.json", {"source": "synthetic"})
        write_new(folder / "worker.json", {"input_receipt": self.ref(folder / "memory.json")})
        return folder

    def predict(self, run, send, status=None):
        folder = self.methods[run]
        return benchmark.predict(self.root, run, self.assets, folder, self.ref(folder / "result.json"),
                                 self.ref(folder / "worker.json"), status=status or self.status,
                                 send=send, registry=self.registry)

    def response(self, response_id, **fields):
        return {**self.status["snapshot"], "id": response_id, **fields}

    def test_marker_checks_and_selection(self):
        for marker in ("RUBRICS.json", "answer-key", "grader verdict", "ground_truth_count"):
            with self.assertRaisesRegex(ValueError, "restricted evaluation marker"):
                benchmark.init(self.base / "other", {**self.plan, "output_format": marker}, self.status)
        with self.assertRaisesRegex(ValueError, "Paseo selection"):
            self.predict("first", Mock(), {"provider": "test-provider", "model": "different"})
        self.assertFalse((self.root / "first").exists())

    def test_chat_endpoint_is_bound_to_provider_and_tool_free(self):
        view = benchmark.retained(self.assets, self.plan, "start")
        self.assertNotIn(b"private PNG metadata", base64.b64decode(view["png_base64"]))
        payload = {**self.status["snapshot"], "policy": "Review", "instructions": ["Skill"],
                   "views": [view], "query": "Classify nuclei", "store": False, "tools": []}
        with patch.dict(os.environ, {"MICROWORLD_PREDICTION_PROVIDER": "different"}):
            with self.assertRaisesRegex(ValueError, "selected Paseo provider"):
                benchmark.chat_request(payload)
        with patch.dict(os.environ, {"MICROWORLD_PREDICTION_PROVIDER": "test-provider"}):
            request = benchmark.chat_request(payload)
        self.assertEqual(request["model"], "selected-model")
        self.assertFalse(request["store"])
        self.assertNotIn("tools", request)
        self.assertEqual(request["messages"][1]["content"][1]["type"], "image_url")
        response = {"id": "r1", "model": "selected-model", "choices": [
            {"finish_reason": "stop", "message": {"content": '{"prediction": {"objects": []}}'}}]}
        self.assertEqual(benchmark.chat_response("test-provider", response),
                         self.response("r1", prediction={"objects": []}))
        response["choices"][0]["message"]["tool_calls"] = ["tool"]
        with self.assertRaisesRegex(ValueError, "input-only"):
            benchmark.chat_response("test-provider", response)

    def test_isolated_replicates_and_audit(self):
        model = Mock(side_effect=[self.response("one", view="detail"),
                                  self.response("two", prediction={"objects": [2]}),
                                  self.response("three", prediction={"objects": [3]})])
        def proof(folder, result, worker, registry):
            return {"status": "INFERENCE_BOUND", "result_sha256": result["sha256"], "trial_id": folder.name}
        with patch.object(benchmark, "verify_result", side_effect=proof):
            self.predict("first", model)
            self.predict("second", model)
            first, second, fresh = [call.args[0] for call in model.call_args_list]
            self.assertEqual(first, fresh)
            self.assertEqual(second["available_views"], [])
            self.assertEqual(first["tools"], [])
            self.assertEqual(first["model"], "selected-model")
            self.assertNotIn("method_run", first)
            self.assertNotIn("private PNG metadata", json.dumps(first))
            audit = benchmark.audit(self.root, self.registry)
            self.assertEqual(len(audit["runs"]), 2)
            self.assertEqual(audit["replicates"], ["first", "second"])
            self.assertEqual(
                [(item["case"], item["mode"], item["kind"]) for item in audit["variants"]],
                [("first", "full_harness", "same_case_variant"),
                 ("first", "model_only", "same_case_variant"),
                 ("second", "full_harness", "same_case_variant"),
                 ("second", "model_only", "same_case_variant")],
            )
            seal_path = self.root / "second/sealed.json"
            seal = json.loads(seal_path.read_text())
            seal["response_ids"] = ["one"]
            seal_path.write_text(json.dumps(seal))
            with self.assertRaisesRegex(ValueError, "Reused prediction response"):
                benchmark.audit(self.root, self.registry)
            (self.root / "first/prediction.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                benchmark.audit(self.root, self.registry)

    def test_agent_only_run_is_worker_free_and_audited(self):
        study = self.base / "agent-study"
        design = benchmark.init(study, {**self.plan, "runs": [], "agent_runs": ["ao"]}, self.status)
        model = Mock(side_effect=[self.response("ao-one", view="detail"),
                                  self.response("ao-two", prediction={"objects": ["ao"]})])
        sealed = benchmark.predict_agent(study, "ao", self.assets, status=self.status, send=model)
        payloads = [call.args[0] for call in model.call_args_list]
        self.assertEqual(payloads[0]["model"], "selected-model")
        for payload in payloads:
            self.assertNotIn("worker_prediction", payload)
            self.assertNotIn("instructions", payload)
            self.assertNotIn("method_run", payload)
            self.assertEqual(payload["tools"], [])
        with patch.dict(os.environ, {"MICROWORLD_PREDICTION_PROVIDER": "test-provider"}):
            request = benchmark.chat_request(payloads[0])
        self.assertFalse(request["store"])
        self.assertEqual(request["messages"][1]["content"][1]["type"], "image_url")
        self.assertEqual(sealed["mode"], "agent_only")
        self.assertFalse({"worker", "worker_prediction", "worker_result", "method_run"} & set(sealed))
        report = benchmark.audit(study, self.registry)
        self.assertEqual(report["design_sha256"], design)
        self.assertEqual([item["mode"] for item in report["variants"]], ["agent_only"])
        self.assertEqual(report["variants"][0]["case"], "ao")
        self.assertEqual(report["variants"][0]["kind"], "same_case_variant")
        self.assertEqual(report["replicates"], ["ao"])
        with self.assertRaisesRegex(ValueError, "Unknown run"):
            benchmark.predict_agent(study, "missing", self.assets, status=self.status, send=model)

    def test_worker_forwards_all_declared_inference_assets(self):
        method = self.methods["first"]
        adapter = method / "adapter.py"
        adapter.write_text("pass")
        weights = method / "weights.pt"
        weights.write_bytes(b"weights")
        encoder = method / "encoder.json"
        encoder.write_text("{}")
        frozen_path = method / "method_plan.frozen.json"
        frozen = json.loads(frozen_path.read_text())
        frozen["plan"]["inference_adapter"] = self.ref(adapter)
        frozen["plan"]["inference_model"] = self.ref(weights)
        frozen["plan"]["inference_assets"] = [self.ref(weights), self.ref(encoder)]
        frozen_path.write_text(json.dumps(frozen))
        bundle = method / "bundle"
        bundle.mkdir()
        write_new(bundle / "receipt.json", {})
        with patch.object(benchmark.subprocess, "run") as run:
            benchmark.worker(self.root, "first", method, bundle, method / "out")
        command = run.call_args.args[0]
        assets = [command[index + 1] for index, value in enumerate(command) if value == "--model-asset"]
        self.assertEqual(set(assets), {str(weights.resolve()), str(encoder.resolve())})
        self.assertNotIn("--model-root", command)

    def test_loopback_bridge_is_stateless_and_maps_model_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            token = Path(folder) / "token"
            token.write_text("secret-token")
            client_token = Path(folder) / "client-token"
            client_token.write_text("client-secret")
            config_path = Path(folder) / "bridge.json"
            config_path.write_text(json.dumps({
                "host": "127.0.0.1", "port": 8765,
                "upstream": "https://provider.example/v1",
                "models": {"tokenhub/deepseek-v4.1-flash-1214": "deepseek-v4.1-flash-1214"},
                "token_file": str(token), "token_env": None,
                "client_token_file": str(client_token), "client_token_env": None,
            }))
            config = benchmark_bridge.load_config(config_path)
            benchmark_bridge.authorize_client(config, "Bearer client-secret")
            with self.assertRaisesRegex(ValueError, "Unauthorized"):
                benchmark_bridge.authorize_client(config, "Bearer wrong")
            payload = {
                "model": "tokenhub/deepseek-v4.1-flash-1214", "store": False, "stream": False,
                "messages": [{"role": "system", "content": "policy"},
                             {"role": "user", "content": "fresh request"}],
            }
            url, body, headers = benchmark_bridge.prepare_request(config, payload)
            self.assertEqual(url, "https://provider.example/v1/chat/completions")
            self.assertEqual(body["model"], "deepseek-v4.1-flash-1214")
            self.assertFalse(body["store"])
            self.assertEqual(headers["Authorization"], "Bearer secret-token")

            class Response:
                def __enter__(self):
                    return __import__("io").BytesIO(json.dumps({
                        "id": "upstream-1", "model": "deepseek-v4.1-flash-1214",
                        "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
                    }).encode())

                def __exit__(self, *args):
                    return False

            class Opener:
                def open(self, request, timeout=0):
                    self.request = request
                    return Response()

            opener = Opener()
            result = benchmark_bridge.proxy(config, payload, opener=opener)
            self.assertEqual(result["model"], payload["model"])
            sent = json.loads(opener.request.data)
            self.assertEqual(sent["model"], "deepseek-v4.1-flash-1214")
            self.assertEqual(opener.request.get_header("Authorization"), "Bearer secret-token")

            with self.assertRaisesRegex(ValueError, "not configured"):
                benchmark_bridge.prepare_request(config, {**payload, "model": "other/model"})
            missing_client = Path(folder) / "missing-client.json"
            missing_client.write_text(json.dumps({
                key: value for key, value in config.items()
                if key not in ("client_token_file", "client_token_env")
            }))
            with self.assertRaisesRegex(ValueError, "client token"):
                benchmark_bridge.load_config(missing_client)
            for change in (
                {"tools": []},
                {"messages": [{"role": "user", "content": "one"},
                              {"role": "assistant", "content": "history"},
                              {"role": "user", "content": "two"}]},
                {"stream": True},
            ):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    benchmark_bridge.prepare_request(config, {**payload, **change})

    def test_legacy_method_requires_verified_current_route(self):
        study = benchmark.design(self.root)
        folder = self.base / "unrouted"
        folder.mkdir()
        write_new(folder / "request.json", self.request)
        write_new(folder / "method_plan.frozen.json", {"plan": {
            "benchmark_session": {"design_sha256": self.digest, "run": "first"},
            "harness_revision": benchmark.CURRENT_REVISION, "query": self.request["query"],
            "source_digest": "synthetic", "task_intake": self.ref(folder / "request.json"),
            "inference_adapter": {"path": "adapter.py"}, "inference_model": {"path": "weights.pt"}}})
        with self.assertRaisesRegex(ValueError, "verified method route"):
            benchmark.method_for(study, "first", folder)
        with patch.object(benchmark, "require_method_route", side_effect=ValueError("route blocked")):
            with self.assertRaisesRegex(ValueError, "route blocked"):
                benchmark.method_for(study, "first", self.methods["first"])

    def test_legacy_reused_outputs_are_rejected(self):
        model = Mock(return_value=self.response("one", prediction={"objects": []}))
        def proof(folder, result, worker, registry):
            return {"status": "INFERENCE_BOUND", "result_sha256": result["sha256"],
                    "trial_id": "first-trial"}

        with patch.object(benchmark, "verify_result", side_effect=proof):
            self.predict("first", model)
        seal_path = self.root / "first/sealed.json"
        seal = json.loads(seal_path.read_text())
        seal["reused_from"] = "older-run"
        seal_path.write_text(json.dumps(seal))
        with self.assertRaisesRegex(ValueError, "cannot be reused"):
            benchmark.audit(self.root, self.registry)

    def test_paseo_benchmark_rejects_paths_inside_the_prior_artifact_archive(self):
        archive = self.base / "coordinator" / "vault"
        with patch.dict(os.environ, {"MICROWORLD_PRIOR_ARTIFACT_ARCHIVE": str(archive)}):
            with self.assertRaisesRegex(ValueError, "Keep the prior-artifact archive outside"):
                benchmark.init(self.base, self.plan, self.status)
            study = self.base / "archive-study"
            benchmark.init(study, self.plan, self.status)
            method = self.methods["first"]
            with self.assertRaisesRegex(ValueError, "inside the coordinator prior-artifact archive"):
                benchmark.predict(study, "first", archive, method, self.ref(method / "result.json"),
                                  self.ref(method / "worker.json"), status=self.status,
                                  send=Mock(), registry=self.registry)

    def test_reject_unlisted_view(self):
        model = Mock(return_value=self.response("one", view="../private"))
        with patch.object(benchmark, "verify_result", return_value={
            "result_sha256": filehash(self.methods["first"] / "result.json")
        }):
            with self.assertRaisesRegex(ValueError, "allowlist"):
                self.predict("first", model)
        self.assertEqual(json.loads((self.root / "first/sealed.json").read_text())["status"], "failed")
