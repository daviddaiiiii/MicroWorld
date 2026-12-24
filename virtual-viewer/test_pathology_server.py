"""Generic pathology release deployment tests without touching a server."""
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase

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
            self.assertTrue((release / 'tools/pathology_intake.py').is_file())
            self.assertTrue((release / 'virtual-viewer/memory_worker.py').is_file())
            (release / 'tools/pathology_intake.py').write_text('changed')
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
