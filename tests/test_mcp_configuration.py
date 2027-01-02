from pathlib import Path
import json
import sys
import tempfile
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Runtime'))
import mcp_config


class MCPConfigurationTests(TestCase):
    def test_configure_preserves_existing_services_and_pins_virtual_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'AGENTS.md').touch()
            bridge = root / 'virtual-viewer/mcp_server.py'
            bridge.parent.mkdir()
            bridge.touch()
            config = root / 'mcp.json'
            config.write_text(json.dumps({'mcpServers': {'microworld': {'command': 'physical'}}, 'other': 42}))
            mcp_config.configure(root)
            mcp_config.configure(root)
            parsed = json.loads(config.read_text())
            self.assertEqual(parsed['mcpServers']['microworld']['command'], 'physical')
            self.assertEqual(parsed['other'], 42)
            for mode in mcp_config.MODES:
                env = parsed['mcpServers'][mcp_config.NAMES[mode]]['env']
                self.assertEqual(env['MICROWORLD_VIRTUAL_STORAGE'], mode)
                self.assertEqual(env['MICROWORLD_VIRTUAL_AGENT_URL'],
                                 'http://127.0.0.1:18768' + ('/server' if mode == 'server' else ''))
            self.assertFalse((root / '.codex').exists())
