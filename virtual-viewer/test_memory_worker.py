"""Exercise the disposable trial against a local image using only synthetic pixels."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from PIL import Image
from app import create_app
from unittest.mock import patch
from memory_worker import configured_image, validate_model_assets
from pathology_trial import collect_outputs, trial_command
from pathology_worker_receipt import verify_worker_receipt


class TrialPolicyTests(unittest.TestCase):
    def test_unconfigured_image_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                configured_image("latest")
            with patch("pathology_trial.Path.is_file", return_value=False):
                with self.assertRaisesRegex(ValueError, "local worker image"):
                    configured_image()

    def test_trial_command_is_unprivileged_and_gpu_scoped(self):
        command = trial_command(
            "test", "sha256:" + "a" * 64, Path("/input"), Path("/output"), {}, 65534, 65534, "2"
        )
        self.assertIn("--network=none", command)
        self.assertIn("--read-only", command)
        self.assertIn("device=2", command)
        self.assertIn("type=bind,src=/input,dst=/trial/input,readonly", command)
        self.assertNotIn("--privileged", command)
        with self.assertRaises(ValueError):
            trial_command("test", "sha256:" + "a" * 64, Path("/input"), Path("/output"), {}, 0, 0, None)

    def test_trial_cannot_supply_its_own_receipt_or_link_to_another_file(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            (output / "memory_worker.json").write_text("{}")
            with self.assertRaises(ValueError):
                collect_outputs(output)
            (output / "memory_worker.json").unlink()
            (output / "link").symlink_to("outside")
            with self.assertRaisesRegex(ValueError, "symlinks"):
                collect_outputs(output)

    def test_historical_worker_contract_is_audit_only(self):
        old = {"isolation": "landlock+seccomp", "completed": True, "network_access": False}
        verify_worker_receipt(old, {"harness_revision": 1})
        with self.assertRaises(ValueError):
            verify_worker_receipt(old, {"harness_revision": 2})

    def test_declared_inference_assets_are_exact_and_do_not_use_model_roots(self):
        from pathology_evidence import filehash

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            weights = root / "weights.pt"
            encoder = root / "encoder.json"
            extra = root / "extra.json"
            root_dir = root / "root"
            root_dir.mkdir()
            weights.write_bytes(b"weights")
            encoder.write_text("{}")
            extra.write_text("{}")

            def ref(path):
                return {"path": path.name, "sha256": filehash(path)}

            method = {"inference_model": ref(weights), "inference_assets": [ref(weights), ref(encoder)]}
            self.assertEqual(
                validate_model_assets(method, root, weights, [weights, encoder], []),
                [weights, encoder],
            )
            with self.assertRaisesRegex(ValueError, "exactly match"):
                validate_model_assets(method, root, weights, [weights, encoder, extra], [])
            with self.assertRaisesRegex(ValueError, "exactly match"):
                validate_model_assets(method, root, weights, [weights], [])
            with self.assertRaisesRegex(ValueError, "model-root"):
                validate_model_assets(method, root, weights, [weights, encoder], [root_dir])


@unittest.skipUnless(os.environ.get("MEMORY_TEST_IMAGE"), "Set MEMORY_TEST_IMAGE to a local Python image ID")
class WorkerTests(unittest.TestCase):
    def test_benchmark_runs_and_audits_a_fresh_trial(self):
        import benchmark_sessions as sessions
        import pathology_method_gate as gate

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
        from test_pathology_method_gate import fixture, evidence, route_fixture

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "method"
            run.mkdir()
            registry = root / "history.jsonl"
            registry.touch()
            plan, _ = fixture(run, registry)
            (run / "method_plan.frozen.json").unlink()
            source = root / "synthetic.png"
            Image.new("RGB", (40, 30), "white").save(source)
            app = create_app(root / "data")
            sid = app.store.ingest(source)["id"]
            app.memory.configure(sid, mpp=[0.5, 0.5], provenance="Synthetic fixture")
            app.memory.capture(sid)
            bundle = run / "bundle"
            app.memory.export(sid, [0, 0, 40, 30], [0.5, 0.5], bundle)
            request = gate.read(run / "task_request.json")
            request["source_digest"] = sid
            status = {"provider": "fixture", "model": "fixture-model"}
            study = root / "study"
            design = sessions.init(
                study,
                {
                    "request": request,
                    "task_scales": ["cell"],
                    "output_format": "Return JSON.",
                    "runs": ["first"],
                    "initial_views": ["start"],
                    "additional_view_budget": 0,
                    "views": {"start": sessions_ref(bundle, "receipt.json")},
                },
                status,
            )
            plan.update(
                source_digest=sid,
                task_intake=evidence(run, "task_request.json", request),
                worker_image=os.environ["MEMORY_TEST_IMAGE"],
                benchmark_session={"design_sha256": design, "run": "first"},
            )
            adapter = run / "adapter.py"
            use_cuda = bool(os.environ.get("MEMORY_TEST_CUDA"))
            adapter.write_text(f"""import json, sys
from pathlib import Path
assert Path(sys.argv[sys.argv.index('--memory-input')+1]).is_file()
if {use_cuda}:
    import torch
    assert torch.cuda.device_count() == 1
    assert (torch.tensor([1., 2.], device='cuda') + 1).cpu().tolist() == [2., 3.]
Path('result.json').write_text(json.dumps({{'score': 0.5}}))
""")
            plan["inference_adapter"] = sessions_ref(run, "adapter.py")
            route_fixture(run, plan)
            evidence(run, "plan.json", plan)
            gate.freeze(run, run / "plan.json", registry)
            with patch.dict(os.environ, {"OPENMHS_FAILURE_REGISTRY": str(registry)}):
                sessions.worker(
                    study, "first", run, bundle, run / "output", image=plan["worker_image"], cuda=use_cuda
                )
            worker = json.loads((run / "output/memory_worker.json").read_text())
            self.assertIs(worker["cuda_initialized"], use_cuda)

            def send(payload):
                self.assertEqual(payload["worker_prediction"], {"score": 0.5})
                self.assertEqual(payload["tools"], [])
                return {**status, "id": "fresh-response", "prediction": {"reviewed": True}}

            sealed = sessions.predict(
                study,
                "first",
                bundle,
                run,
                sessions_ref(run, "output/result.json"),
                sessions_ref(run, "output/memory_worker.json"),
                status=status,
                send=send,
                registry=registry,
            )
            self.assertEqual(sealed["status"], "complete")
            self.assertEqual(sessions.audit(study, registry)["design_sha256"], design)

    def test_runtime_can_read_memory_and_declared_model_root_but_not_originals_or_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = root / "original.png"
            Image.new("RGB", (40, 30), (30, 70, 110)).save(original)
            app = create_app(root / "data")
            sid = app.store.ingest(original)["id"]
            app.memory.configure(sid, mpp=[0.5, 0.5], provenance="Synthetic isolation fixture")
            method_run = root / "method"
            method_run.mkdir()
            app.memory.capture(sid)
            bundle = method_run / "bundle"
            app.memory.export(sid, [0, 0, 40, 30], [0.5, 0.5], bundle)
            (bundle / "not-in-receipt.txt").write_text("Not acquired")
            model_root = root / "model_code"
            model_root.mkdir()
            (model_root / "trusted_model_code.py").write_text(
                'def configured_value(): return "declared root"\n'
            )
            adapter = root / "adapter.py"
            adapter.write_text("""import argparse,json,socket,subprocess,sys
from pathlib import Path
from trusted_model_code import configured_value
p=argparse.ArgumentParser();p.add_argument('--memory-input');p.add_argument('--memory-receipt');p.add_argument('--output');p.add_argument('--original');p.add_argument('--extra');p.add_argument('--torch',action='store_true');p.add_argument('--cuda',action='store_true');a=p.parse_args()
import os, hashlib
assert os.getuid() > 0 and os.getgid() > 0
assert "OPENMHS_FAILURE_REGISTRY" not in os.environ
assert hashlib.sha256(Path(a.memory_input).read_bytes()).hexdigest()==json.loads(Path(a.memory_receipt).read_text())['input_sha256']
assert not Path('/trial/input/memory/not-in-receipt.txt').exists()
assert not Path('/trial/output/old-result.json').exists()
try:Path(a.memory_input).write_bytes(b'changed')
except OSError:pass
else:raise AssertionError('Input was writable')
assert configured_value()=='declared root'
for filename in (a.original,a.extra):
 try:Path(filename).read_bytes()
 except (PermissionError,FileNotFoundError):pass
 else:raise AssertionError('Unacquired file was readable')
assert all(row.split()[0]=='lo' for row in Path('/proc/net/route').read_text().splitlines()[1:])
try:socket.create_connection(('192.0.2.1', 80),timeout=1)
except OSError:pass
else:raise AssertionError('External network was reachable')
child=subprocess.run([sys.executable,'-c','from pathlib import Path; Path('+repr(a.original)+').read_bytes()'],capture_output=True)
assert child.returncode!=0 and (b'FileNotFoundError' in child.stderr or b'PermissionError' in child.stderr)
if a.torch:
 import torch
 assert (torch.tensor([1.,2.])+1).tolist()==[2.,3.]
 if a.cuda:assert (torch.tensor([1.,2.],device='cuda')+1).cpu().tolist()==[2.,3.]
Path(a.output,'checks.json').write_text(json.dumps({'memory_read':True,'declared_model_root_read':True,'original_denied':True,'unlisted_bundle_file_denied':True,'network_denied':True,'child_denied':True,'torch':a.torch}))
""")
            # Synthetic method evidence tests the same mandatory experiment preflight.
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
            from test_pathology_method_gate import fixture, evidence, route_fixture
            import pathology_method_gate as gate

            registry = root / "synthetic_registry.jsonl"
            registry.touch()
            plan, _ = fixture(method_run, registry)
            weights = method_run / "synthetic.pth"
            weights.write_bytes(b"synthetic isolation fixture, not a pathology model")
            plan["inference_model"] = {"path": "synthetic.pth", "sha256": gate.filehash(weights)}
            (method_run / "adapter.py").write_bytes(adapter.read_bytes())
            plan.update(
                worker_image=os.environ["MEMORY_TEST_IMAGE"],
                source_digest=sid,
                inference_adapter={"path": "adapter.py", "sha256": gate.filehash(adapter)},
            )
            request = gate.read(method_run / "task_request.json")
            request["source_digest"] = sid
            plan["task_intake"] = evidence(method_run, "task_request.json", request)
            (method_run / "method_plan.frozen.json").unlink()
            route_fixture(method_run, plan)
            evidence(method_run, "plan.json", plan)
            gate.freeze(method_run, method_run / "plan.json", registry)
            command = [
                os.environ.get("MEMORY_TEST_PYTHON", sys.executable),
                str(Path(__file__).with_name("memory_worker.py")),
                "--image",
                os.environ["MEMORY_TEST_IMAGE"],
                "--bundle",
                str(bundle),
                "--method-run",
                str(method_run),
                "--adapter",
                str(adapter),
                "--output",
                str(method_run / "output"),
                "--model-root",
                str(model_root),
                "--model-asset",
                str(weights),
                "--",
                "--original",
                str(original),
                "--extra",
                str(bundle / "not-in-receipt.txt"),
            ]
            if os.environ.get("MEMORY_TEST_TORCH"):
                command.append("--torch")
            if os.environ.get("MEMORY_TEST_CUDA"):
                command.insert(command.index("--"), "--cuda")
                command.append("--cuda")
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=60,
                env={**os.environ, "OPENMHS_FAILURE_REGISTRY": str(registry)},
            )
            self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)
            worker = json.loads((method_run / "output/memory_worker.json").read_text())
            self.assertTrue(worker["completed"])
            self.assertIs(worker["cuda_initialized"], bool(os.environ.get("MEMORY_TEST_CUDA")))
            self.assertEqual(worker["isolation"], "staged-container-v1")
            self.assertEqual(worker["worker_image"], os.environ["MEMORY_TEST_IMAGE"])
            self.assertFalse(any(method_run.glob(".trial-*")))
            self.assertTrue(
                all(json.loads((method_run / "output/checks.json").read_text()).values())
                if os.environ.get("MEMORY_TEST_TORCH")
                else (method_run / "output/checks.json").is_file()
            )
            from pathology_method_gate import verify_result

            result_ref = {
                "path": "output/checks.json",
                "sha256": gate.filehash(method_run / "output/checks.json"),
            }
            worker_ref = {
                "path": "output/memory_worker.json",
                "sha256": gate.filehash(method_run / "output/memory_worker.json"),
            }
            self.assertEqual(
                verify_result(method_run, result_ref, worker_ref, registry)["status"], "INFERENCE_BOUND"
            )
            (method_run / "output/old-result.json").write_text("previous trial")
            command[command.index("--output") + 1] = str(method_run / "second")
            again = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=60,
                env={**os.environ, "OPENMHS_FAILURE_REGISTRY": str(registry)},
            )
            self.assertEqual(again.returncode, 0, again.stderr)
            second = json.loads((method_run / "second/memory_worker.json").read_text())
            self.assertNotEqual(worker["trial_id"], second["trial_id"])


def sessions_ref(root, name):
    from pathology_evidence import filehash

    return {"path": name, "sha256": filehash(root / name)}


if __name__ == "__main__":
    unittest.main()
