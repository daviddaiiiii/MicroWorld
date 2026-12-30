"""Private deployment settings shared by HTTP, MCP and execution adapters."""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

SETTINGS_PATH = Path(os.environ.get('MICROWORLD_VIRTUAL_CONFIG', Path(__file__).with_name('viewer.local.json')))
SETTINGS = json.loads(SETTINGS_PATH.read_text()) if SETTINGS_PATH.exists() else {}
SERVER_MODE = SETTINGS.get('execution_mode') == 'server'
DEFAULT_LOCAL_VIEWER_PORT = 18767
TASK_SCALES = ("nuclear", "cell", "structure", "wsi")


def server_alias():
    alias = SETTINGS.get('ssh_alias', 'microscope-gpu')
    if not isinstance(alias, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', alias):
        raise ValueError('Ask the user which registered server to use')
    return alias


def local_viewer_port():
    override = os.environ.get('MICROWORLD_VIRTUAL_PORT')
    if override is None:
        viewer_url = urlsplit(SETTINGS.get('server_url', ''))
        if viewer_url.hostname not in {None, 'localhost', '127.0.0.1', '::1'}:
            raise ValueError('Viewer connection must use a loopback address')
        port = viewer_url.port if viewer_url.port is not None else DEFAULT_LOCAL_VIEWER_PORT
    else:
        port = int(override)
    if not 1 <= port <= 65531:
        raise ValueError('Viewer port must leave room for its agent and GPU server forwards')
    return port


def viewer_agent_url():
    if SERVER_MODE:
        return SETTINGS.get('agent_url', 'http://127.0.0.1:8771')
    if 'MICROWORLD_VIRTUAL_PORT' not in os.environ and 'agent_url' in SETTINGS:
        return SETTINGS['agent_url']
    return f'http://127.0.0.1:{local_viewer_port() + 1}'


def merge_server_config(existing, overrides):
    workspace = Path(overrides['server_workspace'])
    defaults = dict(data_dir=str(workspace / 'virtual-viewer-data'), additional_storage_roots=[],
                    server_url='http://127.0.0.1:8767', agent_url='http://127.0.0.1:8771',
                    agent_port=8771, tile_cache_mib=256)
    return {**defaults, **existing, **overrides}
