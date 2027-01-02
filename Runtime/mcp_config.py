"""Configure MicroWorld's MCP connections for agent clients."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

MODES = ('local', 'server')
NAMES = {mode: f'microworld_virtual_{mode}' for mode in MODES}


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
        file.write(content)
        temporary = Path(file.name)
    temporary.replace(path)


def workflow_directory(root):
    if (root / 'AGENTS.md').is_file():
        return root
    # The signed app ships the same workflow for installations without a checkout.
    bundled = root / 'MicroWorld.app/Contents/Resources/VirtualViewer'
    workspace = root / 'Workspace/VirtualPathology'
    workspace.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bundled / 'AGENTS.md', workspace / 'AGENTS.md')
    for name in ('pathology_harness', 'virtual-viewer'):
        target = workspace / name
        if not target.exists() and not target.is_symlink():
            target.symlink_to(bundled / name, target_is_directory=True)
    return workspace


def entries(root):
    python = root / 'MicroWorld.app/Contents/Resources/Python/bin/python3'
    if not python.is_file():
        python = Path(sys.executable)
    bridge = root / 'virtual-viewer/mcp_server.py'
    if not bridge.is_file():
        bridge = root / 'MicroWorld.app/Contents/Resources/VirtualViewer/virtual-viewer/mcp_server.py'
    if not bridge.is_file():
        raise FileNotFoundError('MicroWorld virtual MCP bridge is missing')
    return {NAMES[mode]: {'command': str(python), 'args': ['-B', str(bridge)],
                         'env': {'MICROWORLD_VIRTUAL_STORAGE': mode,
                                 'MICROWORLD_VIRTUAL_AGENT_URL': f'http://127.0.0.1:18768' + ('/server' if mode == 'server' else '')}}
            for mode in MODES}


def configure(root):
    project = workflow_directory(root)
    servers = entries(root)
    config = project / 'mcp.json'
    previous = json.loads(config.read_text()) if config.exists() else {}
    previous.setdefault('mcpServers', {}).update(servers)
    atomic_write(config, json.dumps(previous, indent=2) + '\n')
    return project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('action', choices=('configure',))
    args = parser.parse_args()
    root = args.root.resolve()
    print(json.dumps({'project': str(configure(root)), 'services': list(NAMES.values())}))


if __name__ == '__main__':
    main()
