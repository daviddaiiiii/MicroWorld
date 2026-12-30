"""Generic pathology release deployment tests without touching a server."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless

import pathology_server


class LocalRemote:
    def __init__(self, directory):
        self.workspace = directory
        self.python = sys.executable
        self.gpus = ['2']

    def execute(self, code, timeout=60):
        return subprocess.run([sys.executable, '-'], cwd=self.workspace, input=code,
                              capture_output=True, text=True, check=True, timeout=timeout).stdout


class PathologyServerTests(TestCase):
    @skipUnless(os.environ.get('MEMORY_TEST_IMAGE'), 'Requires a local Python image ID')
    def test_worker_image_registration_preserves_coordinator(self):
        with tempfile.TemporaryDirectory() as folder:
            remote = LocalRemote(folder)
            config = Path(folder) / 'runtime/microworld-pathology/runtime.local.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({'analysis_python': sys.executable}))
            image = os.environ['MEMORY_TEST_IMAGE']
            result = pathology_server.select_worker_image(remote, image)
            self.assertTrue(result['configured'])
            self.assertEqual(json.loads(config.read_text()), {'worker_image': image, 'analysis_python': sys.executable})
            with self.assertRaises(ValueError):
                pathology_server.select_worker_image(remote, 'latest')

    def test_release_is_verified_idempotent_and_separate_from_live_viewer(self):
        with tempfile.TemporaryDirectory() as folder:
            remote = LocalRemote(folder)
            existing = Path(folder) / 'OpenMHS'
            existing.mkdir()
            (existing / 'marker').write_text('live viewer')
            first = pathology_server.install(remote)
            self.assertTrue(first['verified'])
            self.assertEqual(pathology_server.install(remote), first)
            self.assertEqual((existing / 'marker').read_text(), 'live viewer')
            release = Path(folder) / pathology_server.release_path(first['release'])
            self.assertTrue((release / 'pathology_harness/scripts/pathology_intake.py').is_file())
            for name in ('harness.py', 'benchmark_sessions.py', 'skills/cell/SKILL.md',
                         'scripts/pathology_checkpoints.py', 'scripts/pathology_routes.py', 'scripts/pathology_plan.py',
                         'skills/structure/SKILL.md', 'skills/wsi/SKILL.md', 'data_catalog/datasets.json'):
                self.assertTrue((release / 'pathology_harness' / name).is_file())
            self.assertFalse((release / 'pathology_harness/server.local.md').exists())
            self.assertTrue((release / 'virtual-viewer/memory_worker.py').is_file())
            (release / 'pathology_harness/scripts/pathology_intake.py').write_text('changed')
            with self.assertRaises(subprocess.CalledProcessError):
                pathology_server.install(remote)

    def test_worker_uses_allocated_gpu_and_explicit_runtime(self):
        remote = LocalRemote('/tmp/test-workspace')
        cmd = pathology_server.command(remote, 'virtual-viewer/memory_worker.py',
                                       ['--method-run', 'folder with spaces'], True, '/verified/python')
        self.assertIn('CUDA_VISIBLE_DEVICES=2', cmd)
        self.assertIn('/verified/python', cmd)
        self.assertIn("'folder with spaces'", cmd)
        self.assertIn('/runtime/microworld-pathology/', cmd)
        with self.assertRaises(ValueError):
            pathology_server.command(remote, 'virtual-viewer/memory_worker.py', [], False)
        with self.assertRaises(ValueError):
            pathology_server.command(remote, 'other-script.py', [], False)

    def test_only_benchmark_worker_is_exposed_to_server(self):
        remote = LocalRemote('/tmp/test-workspace')
        script = 'pathology_harness/benchmark_sessions.py'
        cmd = pathology_server.command(remote, script, ['worker', '--run', 'first'], True)
        self.assertIn('CUDA_VISIBLE_DEVICES=2', cmd)
        with self.assertRaises(ValueError):
            pathology_server.command(remote, script, ['predict'], True)
        with self.assertRaises(ValueError):
            pathology_server.command(remote, script, ['worker'], False)
