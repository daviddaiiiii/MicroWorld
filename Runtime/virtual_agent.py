"""Configure MicroWorld's virtual agent connections and launch a pinned Codex session."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import tomllib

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
    for name in ('pathology', 'tools', 'virtual-viewer'):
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


def mcp_toml(servers):
    sections = []
    for name, entry in servers.items():
        lines = [f'[mcp_servers.{name}]', f'command = {json.dumps(entry["command"])}',
                 f'args = {json.dumps(entry["args"])}', 'startup_timeout_sec = 15', 'tool_timeout_sec = 150',
                 f'[mcp_servers.{name}.env]']
        lines.extend(f'{key} = {json.dumps(value)}' for key, value in entry['env'].items())
        sections.append('\n'.join(lines))
    return '\n\n'.join(sections) + '\n'


def configure(root):
    project = workflow_directory(root)
    servers = entries(root)
    config = project / '.codex/config.toml'
    previous = config.read_text() if config.exists() else ''
    # Keep all project settings and the physical microscope's configuration.
    # Replace only our own two generated MCP tables.
    retained = []
    skip = False
    for line in previous.splitlines(keepends=True):
        if re.match(r'^\s*\[', line):
            skip = any(re.match(r'^\s*\[mcp_servers\.' + name + r'(?:\.|\])', line) for name in NAMES.values())
        if not skip:
            retained.append(line)
    merged = ''.join(retained).rstrip() + '\n\n' + mcp_toml(servers)
    tomllib.loads(merged)
    atomic_write(config, merged)
    legacy = project / 'mcp.json'
    previous_json = json.loads(legacy.read_text()) if legacy.exists() else {}
    previous_json.setdefault('mcpServers', {}).update(servers)
    atomic_write(legacy, json.dumps(previous_json, indent=2) + '\n')
    return project


def launch(root, mode):
    project = configure(root)
    bundled_cli = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')
    cli = shutil.which('codex') or (str(bundled_cli) if bundled_cli.is_file() else None)
    if not cli:
        raise RuntimeError('Install the Codex CLI to open an agent session. You can also open the project in Codex.')
    history = root / 'ConversationHistory' / ('VirtualServer' if mode == 'server' else 'VirtualLocal') / 'Codex'
    history.mkdir(parents=True, exist_ok=True)
    name = NAMES[mode]
    # Pin a native session to the selected storage, even if project settings
    # also contain a microscope or the other virtual workspace.
    selected = entries(root)[name]
    args = [cli, '-c', 'cli_auth_credentials_store="keyring"', '-c', f'mcp_servers.{name}.command={json.dumps(selected["command"])}',
            '-c', f'mcp_servers.{name}.args={json.dumps(selected["args"])}', '-c', f'mcp_servers.{name}.tool_timeout_sec=150']
    for key, value in selected['env'].items():
        args += ['-c', f'mcp_servers.{name}.env.{key}={json.dumps(value)}']
    for other in {'microworld', *NAMES.values()} - {name}:
        args += ['-c', f'mcp_servers.{other}.enabled=false']
    env = {**os.environ, 'CODEX_HOME': str(history)}
    os.chdir(project)
    os.execve(cli, args, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('action', choices=('configure', *MODES))
    args = parser.parse_args()
    root = args.root.resolve()
    if args.action == 'configure':
        print(json.dumps({'project': str(configure(root)), 'services': list(NAMES.values())}))
    else:
        launch(root, args.action)


if __name__ == '__main__':
    main()
