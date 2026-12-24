from pathlib import Path
import sys
import tempfile
import tomllib
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Runtime'))
import virtual_agent


class VirtualAgentConfigurationTests(TestCase):
    def test_reconfigure_preserves_physical_service_and_pins_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'AGENTS.md').touch()
            bridge = root / 'virtual-viewer/mcp_server.py'
            bridge.parent.mkdir()
            bridge.touch()
            config = root / '.codex/config.toml'
            config.parent.mkdir()
            config.write_text('[mcp_servers.microworld]\ncommand = "physical"\n[other]\nvalue = 42\n')
            virtual_agent.configure(root)
            virtual_agent.configure(root)
            parsed = tomllib.loads(config.read_text())
            self.assertEqual(parsed['mcp_servers']['microworld']['command'], 'physical')
            self.assertEqual(parsed['other']['value'], 42)
            for mode in virtual_agent.MODES:
                env = parsed['mcp_servers'][virtual_agent.NAMES[mode]]['env']
                self.assertEqual(env['MICROWORLD_VIRTUAL_STORAGE'], mode)
                self.assertEqual(env['MICROWORLD_VIRTUAL_AGENT_URL'],
                                 'http://127.0.0.1:18768' + ('/server' if mode == 'server' else ''))

    def test_native_agent_disables_other_storage_and_physical_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'AGENTS.md').touch()
            (root / 'virtual-viewer').mkdir()
            (root / 'virtual-viewer/mcp_server.py').touch()
            with patch.object(virtual_agent.shutil, 'which', return_value='/codex'), \
                 patch.object(virtual_agent.os, 'execve') as execute, \
                 patch.object(virtual_agent.os, 'chdir'):
                virtual_agent.launch(root, 'server')
            _, argv, env = execute.call_args.args
            self.assertIn('mcp_servers.microworld_virtual_local.enabled=false', argv)
            self.assertIn('mcp_servers.microworld.enabled=false', argv)
            self.assertIn('mcp_servers.microworld_virtual_server.env.MICROWORLD_VIRTUAL_STORAGE="server"', argv)
            self.assertIn('VirtualServer', env['CODEX_HOME'])
