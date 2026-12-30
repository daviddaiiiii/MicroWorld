"""Use the stable OpenSSH alias to find and run in the server deployment."""
import json
import re
import shlex
import subprocess
import sys
from settings import SETTINGS, SERVER_MODE, server_alias
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def ssh_command(alias):
    resolved = subprocess.run(['ssh', '-G', alias], capture_output=True, text=True)
    host = re.search(r'^hostname (.+)$', resolved.stdout, re.M)
    if resolved.returncode or not host or host.group(1) == alias:
        raise ValueError('No registered SSH server resolved. Ask the user which server to use.')
    return ['ssh', '-o', 'BatchMode=yes', alias]


class Remote:
    def __init__(self):
        self.local = SERVER_MODE
        if self.local:
            self.alias = ''
            self.ssh = []
            self.configure(SETTINGS)
            private = Path(self.workspace) / 'runtime/microworld-pathology/runtime.local.json'
            if private.is_file():
                settings = json.loads(private.read_text())
                if 'analysis_python' not in settings:
                    return
                selected = settings['analysis_python']
                if not selected or not Path(selected).is_absolute() or not Path(selected).is_file():
                    raise ValueError('MicroWorld analysis runtime is unavailable')
                self.python = selected
            return
        self.alias = server_alias()
        self.ssh = ssh_command(self.alias)

        handoff = REPO / 'pathology_harness/server.local.md'
        if not handoff.is_file():
            handoff = REPO / 'pathology/server.local.md'
        if handoff.is_file():
            self.configure(self.read_legacy_handoff(handoff.read_text()))
        else:
            self.configure(self.read_server_settings())

    @staticmethod
    def read_legacy_handoff(handoff):
        def field(name):
            match = re.search(r'\*\*' + re.escape(name) + r':\*\*[ \t]*`([^`\n]+)`', handoff)
            if not match:
                raise ValueError('Missing local server handoff field: ' + name)
            return match.group(1)
        extra_roots = re.search(
            r'^\*\*Additional viewer storage roots:\*\*[ \t]*\n((?:[ \t]*-[ \t]*`[^`\n]+`[ \t]*\n?)+)',
            handoff, re.M)
        allocation = re.search(r'\*\*Permitted GPU IDs:\*\*([^\n]+)', handoff)
        values = {'server_workspace': field('Remote workspace'), 'storage_path': field('Remote home/storage check path'),
                  'analysis_python': field('Documented Python executable'),
                  'gpu_ids': re.findall(r'`(\d+)`', allocation.group(1)) if allocation else []}
        if extra_roots:
            values['additional_storage_roots'] = re.findall(r'^[ \t]*-[ \t]*`([^`\n]+)`[ \t]*$', extra_roots.group(1), re.M)
        return values

    def read_server_settings(self):
        command = 'file="$HOME/.config/openmhs/viewer.json"; test -f "$file" || exit 44; cat "$file"'
        try:
            result = subprocess.run(self.ssh + [command], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Timed out reading the OpenMHS deployment over SSH') from None
        if result.returncode == 44:
            raise RuntimeError('Register the server deployment at ~/.config/openmhs/viewer.json or use the local handoff')
        if result.returncode:
            raise RuntimeError('Could not read the OpenMHS deployment over SSH')
        try:
            settings = json.loads(result.stdout)
        except ValueError:
            raise ValueError('The OpenMHS server deployment must be valid JSON') from None
        if not isinstance(settings, dict) or settings.get('execution_mode') != 'server':
            raise ValueError('The OpenMHS server deployment must declare execution_mode: server')
        return settings

    def configure(self, values):
        self.workspace = values['server_workspace']
        self.storage = values.get('storage_path', self.workspace)
        self.python = values['analysis_python']
        self.additional_storage_roots = values.get('additional_storage_roots')
        self.gpus = [str(x) for x in values['gpu_ids']]
        if not all(isinstance(path, str) and Path(path).is_absolute() for path in (self.workspace, self.storage, self.python)):
            raise ValueError('The OpenMHS deployment requires absolute workspace, storage and Python paths')
        if not self.gpus:
            raise ValueError('No permitted GPU allocation in the OpenMHS deployment')

    def redact(self, value):
        for private in (self.workspace, self.storage, self.python, self.alias):
            if private: value = value.replace(private, '<local-handoff>')
        # Suppress raw connection errors/commands; only publish portable structured records.
        return value

    def execute(self, code, timeout=120):
        command = 'cd ' + shlex.quote(self.workspace) + ' && ' + shlex.quote(self.python) + ' -'
        try:
            run = subprocess.run([self.python, '-'] if self.local else self.ssh + [command],
                                 cwd=self.workspace if self.local else None,
                                 input=code, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Remote command timed out; inspect its state before retrying') from None
        if run.returncode:
            # Do not copy account/host/path details from SSH or Python tracebacks into reports.
            raise RuntimeError('Remote command failed (exit %s); connection details withheld' % run.returncode)
        return run.stdout

    def preflight(self):
        code = '''import json,sys,shutil,subprocess,os
from pathlib import Path
root=Path.cwd()
try:
 import torch,numpy,scipy,PIL
 imports=True;cuda=bool(torch.cuda.is_available())
except Exception:
 imports=False;cuda=False
gpu=subprocess.run(['nvidia-smi','--query-gpu=index,memory.free,memory.total,utilization.gpu','--format=csv,noheader,nounits'],capture_output=True,text=True)
ps=subprocess.run(['ps','-ef'],capture_output=True,text=True)
tmux=subprocess.run(['tmux','ls'],capture_output=True,text=True)
disk=shutil.disk_usage(STORAGE)
print(json.dumps({'runtime':{'python':sys.version.split()[0],'cuda_available':cuda and gpu.returncode==0,'imports_passed':imports},'disk_free_gib':round(disk.free/1024**3,1),'gpu_rows':gpu.stdout.strip().splitlines(),'allocated_gpu_ids':ALLOCATIONS,'process_inventory_checked':ps.returncode==0,'process_count':len(ps.stdout.splitlines()),'tmux_checked':True,'tmux_session_count':len(tmux.stdout.splitlines()) if tmux.returncode==0 else 0}))
'''.replace('STORAGE', repr(self.storage)).replace('ALLOCATIONS', repr(self.gpus))
        output = json.loads(self.execute(code))
        return output


if __name__ == '__main__':
    try:
        record = Remote().preflight()
        print(json.dumps({k:record[k] for k in ('runtime','process_inventory_checked','tmux_checked')}, indent=2))
    except Exception as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)}))
        raise SystemExit(1)
