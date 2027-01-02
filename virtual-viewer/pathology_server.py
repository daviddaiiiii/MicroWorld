"""Run MicroWorld's generic pathology workflow on the registered OpenMHS server."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import zlib
from remote import Remote

ROOT = Path(__file__).resolve().parents[1]
UTILITIES = {
    'virtual-viewer/pipeline.py', 'virtual-viewer/memory_export.py',
    'virtual-viewer/memory_worker.py', 'pathology_harness/scripts/pathology_intake.py',
    'pathology_harness/scripts/pathology_setup.py', 'pathology_harness/scripts/pathology_method_gate.py',
    'pathology_harness/scripts/pathology_isolation.py',
    'pathology_harness/harness.py', 'pathology_harness/build_catalog.py',
    'pathology_harness/benchmark_sessions.py',
}
APPROVAL_COMMANDS = {
    'decide-selection', 'decide-prior-artifact', 'decide-checkpoint',
    'decide-adaptation', 'decide-adapted-checkpoint', 'authorize-adaptation',
}


def release_files():
    names = set(UTILITIES)
    harness = ROOT / 'pathology_harness'
    for pattern in ('scripts/pathology_*.py', 'skills.py', 'skills/*/SKILL.md', 'data_catalog/*.json',
                    'data_catalog/acquisitions/*.json', 'data_catalog/README.md',
                    'CURRENT_CASE.template.md', 'model_catalog.md',
                    'virtual_scanning.md', 'microworld.md', 'benchmark_prompts.md'):
        names.update(str(path.relative_to(ROOT)) for path in harness.glob(pattern)
                     if path.is_file() and not path.is_symlink() and '.local.' not in path.name)
    names.update('virtual-viewer/' + name for name in (
        'collect.py', 'remote.py', 'store.py', 'memory.py', 'settings.py', 'mcp_server.py',
        'slide_records.py', 'analysis_status.py', 'analysis_server.py'))
    names.add('pathology_harness/benchmark_bridge.py')
    files = {name: (ROOT / name).read_bytes() for name in sorted(names)}
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    revision = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    return revision, files, hashes


def release_path(revision):
    return Path('runtime/microworld-pathology') / revision


def install(remote):
    revision, files, hashes = release_files()
    payload = {name: base64.b64encode(data).decode() for name, data in files.items()}
    packed = base64.b64encode(zlib.compress(json.dumps(payload).encode(), level=9)).decode()
    # Publish a content-addressed copy alongside the OpenMHS service. Retries
    # verify the existing bytes. No live files or deployment links are replaced.
    code = '''import base64, hashlib, json, os, shutil, tempfile, zlib
from pathlib import Path
root=Path.cwd()
parent=root/'runtime/microworld-pathology'
parent.mkdir(parents=True,exist_ok=True)
release=parent/REVISION
expected=HASHES

def verify(directory):
    return directory.is_dir() and all((directory/name).is_file() and hashlib.sha256((directory/name).read_bytes()).hexdigest()==digest for name,digest in expected.items())

if release.exists():
    if not verify(release): raise RuntimeError('Existing workflow release differs')
else:
    draft=Path(tempfile.mkdtemp(prefix='.workflow-',dir=parent))
    try:
        payload=json.loads(zlib.decompress(base64.b64decode(PACKED)))
        for name,data in payload.items():
            path=draft/name;path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(base64.b64decode(data,validate=True))
        if not verify(draft): raise RuntimeError('Workflow release checksum mismatch')
        try: draft.rename(release)
        except FileExistsError:
            if not verify(release): raise
    finally:
        if draft.exists(): shutil.rmtree(draft)
print(json.dumps({'release':REVISION,'verified':verify(release),'files':len(expected)}))
'''.replace('REVISION', repr(revision)).replace('HASHES', repr(hashes)).replace('PACKED', repr(packed))
    return json.loads(remote.execute(code, timeout=180))


def selected_runtime(remote):
    code = """import json
from pathlib import Path
path=Path('runtime/microworld-pathology/runtime.local.json')
print(json.dumps(json.loads(path.read_text()).get('analysis_python') if path.is_file() else None))
"""
    value = json.loads(remote.execute(code))
    if value is not None and (not isinstance(value, str) or not Path(value).is_absolute()):
        raise ValueError('Invalid private MicroWorld analysis runtime configuration')
    return value or remote.python


def select_runtime(remote, python):
    if not Path(python).is_absolute():
        raise ValueError('Supply the absolute path to a verified existing server Python')
    code = """import json, os, subprocess, tempfile
from pathlib import Path
python=Path(PYTHON)
check='import json,sys,torch,numpy,scipy,PIL;print(json.dumps(dict(python=sys.version.split()[0],torch=torch.__version__,cuda=torch.cuda.is_available(),numpy=numpy.__version__,scipy=scipy.__version__,pillow=PIL.__version__)))'
result=subprocess.run([str(python),'-c',check],capture_output=True,text=True,env={**os.environ,'CUDA_VISIBLE_DEVICES':GPU},timeout=60)
if result.returncode:raise RuntimeError('Candidate runtime did not pass required imports')
metadata=json.loads(result.stdout.splitlines()[-1])
if not metadata['cuda']:raise RuntimeError('Candidate runtime cannot access allocated CUDA')
folder=Path('runtime/microworld-pathology');folder.mkdir(parents=True,exist_ok=True)
with tempfile.NamedTemporaryFile(mode='w',dir=folder,delete=False) as draft:
    config=folder/'runtime.local.json'
    settings=json.loads(config.read_text()) if config.is_file() else {}
    json.dump({**settings,'analysis_python':str(python),'verified':metadata},draft)
Path(draft.name).replace(folder/'runtime.local.json')
print(json.dumps({'configured':True,'runtime':metadata}))
""".replace('PYTHON',repr(python)).replace('GPU',repr(remote.gpus[0]))
    return json.loads(remote.execute(code))


def select_worker_image(remote, image):
    """Verify an installed image without touching model inputs or pulling from a registry."""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("Supply a local worker image ID (sha256:...)")
    code = """import json, subprocess, tempfile
from pathlib import Path
image=IMAGE
result=subprocess.run(['docker','run','--rm','--pull=never','--network=none','--read-only',
                       '--user','65534:65534','--cap-drop=ALL','--security-opt=no-new-privileges',
                       '--entrypoint','python3',image,'-I','-B','-c','import sys;print(sys.version.split()[0])'],
                      capture_output=True,text=True,timeout=60)
if result.returncode:raise RuntimeError('Worker image failed the isolated Python probe')
folder=Path('runtime/microworld-pathology');folder.mkdir(parents=True,exist_ok=True)
config=folder/'runtime.local.json'
settings=json.loads(config.read_text()) if config.is_file() else {}
with tempfile.NamedTemporaryFile(mode='w',dir=folder,delete=False) as draft:
    json.dump({**settings,'worker_image':image},draft)
Path(draft.name).replace(config)
print(json.dumps({'configured':True,'worker_image':image,'python':result.stdout.strip()}))
""".replace("IMAGE", repr(image))
    return json.loads(remote.execute(code, timeout=90))


def start_results(remote):
    revision, _, _ = release_files()
    python = selected_runtime(remote)
    code = """import json,os,shlex,subprocess,time,urllib.request
from pathlib import Path
root=Path.cwd();release=root/RELEASE;session='microworld-pathology-results'
if not (release/'virtual-viewer/analysis_server.py').is_file():raise RuntimeError('Install the workflow release first')
http=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def health():
    try:
        with http.open('http://127.0.0.1:8772/api/health',timeout=2) as response:return json.load(response)
    except Exception:return None
current=health()
if current and current.get('application')!='microworld_pathology_results':raise RuntimeError('Results port is occupied by another service')
if current and current.get('release')==REVISION:
    print(json.dumps({'ready':True,'release':REVISION,'existing':True}));raise SystemExit(0)
owned=subprocess.run(['tmux','has-session','-t',session],capture_output=True).returncode==0
if owned:
    if not current or current.get('application')!='microworld_pathology_results':raise RuntimeError('Existing results session requires inspection before restart')
    subprocess.run(['tmux','kill-session','-t',session],check=True)
argv=['env', 'MICROWORLD_VIRTUAL_CONFIG='+str(root/'runtime/viewer.local.json'),PYTHON,str(release/'virtual-viewer/analysis_server.py'),'--release',REVISION]
log=root/'runtime/microworld-pathology/results.log'
subprocess.run(['tmux','new-session','-d','-s',session,shlex.join(argv)+' >> '+shlex.quote(str(log))+' 2>&1'],check=True)
for attempt in range(30):
    current=health()
    if current and current.get('release')==REVISION:
        print(json.dumps({'ready':True,'release':REVISION,'existing':False}));break
    time.sleep(1)
else:raise RuntimeError('MicroWorld results service did not become ready')
""".replace('RELEASE',repr(str(release_path(revision)))).replace('REVISION',repr(revision)).replace('PYTHON',repr(python))
    return json.loads(remote.execute(code, timeout=90))


def verify_installed_release(remote, revision, hashes):
    code = '''import hashlib,json
from pathlib import Path
release=Path(RELEASE)
expected=HASHES
verified=(release.is_dir() and release.name==REVISION and all(
    (release/name).is_file() and hashlib.sha256((release/name).read_bytes()).hexdigest()==digest
    for name,digest in expected.items()))
print(json.dumps({'release':REVISION,'verified':bool(verified)}))
'''.replace('RELEASE', repr(str(release_path(revision)))).replace('REVISION', repr(revision)).replace('HASHES', repr(hashes))
    try:
        result = json.loads(remote.execute(code, timeout=60))
    except Exception as exc:
        raise ValueError(
            'No verified workflow release is installed on the server; run pathology_server.py install'
        ) from exc
    if not isinstance(result, dict) or result.get('verified') is not True:
        raise ValueError(
            'Installed workflow release is missing or does not match the local release; '
            'run pathology_server.py install'
        )
    return result


def command(remote, script, args, analysis=False, runtime=None):
    if script not in UTILITIES:
        raise ValueError('Select a tracked pathology workflow utility')
    if script == 'pathology_harness/scripts/pathology_method_gate.py' and args and args[0] in APPROVAL_COMMANDS:
        raise ValueError(
            'User approval decisions must run in the user Paseo session so the harness can verify '
            'the user transcript; do not route decision-writing commands through the server helper'
        )
    benchmark = script == 'pathology_harness/benchmark_sessions.py'
    if benchmark and (not args or args[0] != 'worker'):
        raise ValueError('Only the isolated benchmark worker runs through the server helper')
    if (script == 'virtual-viewer/memory_worker.py' or benchmark) != analysis:
        raise ValueError('Use --analysis-runtime for the isolated memory worker')
    if runtime and (not (analysis or script.startswith('pathology_harness/')) or not Path(runtime).is_absolute()):
        raise ValueError('The optional analysis runtime must be a verified absolute Python executable on the server')
    root = Path(remote.workspace)
    revision, _, hashes = release_files()
    verify_installed_release(remote, revision, hashes)
    release = root / release_path(revision)
    env = ['env', f'MICROWORLD_VIRTUAL_CONFIG={root}/runtime/viewer.local.json',
           f'MICROWORLD_WORKFLOW_RELEASE={revision}', 'PYTHONDONTWRITEBYTECODE=1']
    if analysis:
        env.append('CUDA_VISIBLE_DEVICES=' + remote.gpus[0])
    python = (runtime or remote.python) if analysis or script.startswith('pathology_harness/') else str(root / '.venvs/virtual-viewer/bin/python')
    argv = [*env, python, str(release / script), *args]
    return 'cd ' + shlex.quote(str(root)) + ' && ' + shlex.join(argv)


def preflight(remote):
    record = remote.preflight()
    revision, _, hashes = release_files()
    # Connectivity and environment checks only. No weights or specimen data.
    code = '''import hashlib,json,os,sys,importlib,subprocess,urllib.request
from pathlib import Path
root=Path.cwd(); release=root/RELEASE; expected=HASHES
runtime={'python':sys.version.split()[0]}
for name in ('torch','numpy','scipy','PIL'):
    try:
        module=importlib.import_module(name)
        runtime[name]={'imported':True,'version':str(getattr(module,'__version__','unknown'))}
        if name=='torch':runtime['cuda_available']=bool(module.cuda.is_available())
    except Exception as exc:
        runtime[name]={'imported':False,'error_type':type(exc).__name__}
runtime.setdefault('cuda_available',False)
python=root/'.venvs/virtual-viewer/bin/python'
viewer=subprocess.run([str(python),'-c','import PIL, openslide, flask'],capture_output=True).returncode==0 if python.is_file() else False
verified=release.is_dir() and all((release/name).is_file() and hashlib.sha256((release/name).read_bytes()).hexdigest()==digest for name,digest in expected.items())
private=root/'runtime/microworld-pathology/runtime.local.json'
selected=None
settings=json.loads(private.read_text()) if private.is_file() else {}
image=settings.get('worker_image')
trial={'image':image,'available':False}
if image:
    try:
        probe=subprocess.run(['docker','image','inspect','--format','{{.Id}}',image],capture_output=True,text=True,timeout=20)
        trial['available']=probe.returncode==0 and probe.stdout.strip()==image
    except (OSError,subprocess.TimeoutExpired):
        pass
if settings.get('analysis_python'):
    selected_python=settings['analysis_python']
    probe='import json,sys,torch,numpy,scipy,PIL;print(json.dumps(dict(python=sys.version.split()[0],torch=torch.__version__,cuda_available=torch.cuda.is_available())))'
    result=subprocess.run([selected_python,'-c',probe],capture_output=True,text=True,timeout=60)
    selected=json.loads(result.stdout.splitlines()[-1]) if result.returncode==0 else {'cuda_available':False,'imports_passed':False}
results_ready=False
try:
    http=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with http.open('http://127.0.0.1:8772/api/health',timeout=3) as response:
        health=json.load(response)
    results_ready=health.get('application')=='microworld_pathology_results' and health.get('release')==Path(RELEASE).name
except Exception:
    pass
archive=Path(os.environ.get('MICROWORLD_PRIOR_ARTIFACT_ARCHIVE') or (Path.home()/'.microworld'/'prior-artifacts')).expanduser().resolve()
print(json.dumps({'registered_analysis_runtime':runtime,'selected_microworld_runtime':selected,'worker_image':trial,'viewer_imports_passed':viewer,'workflow_verified':verified,'results_ready':results_ready,'prior_artifact_archive':str(archive),'prior_artifact_archive_exists':archive.is_dir()}))
'''.replace('RELEASE', repr(str(release_path(revision)))).replace('HASHES', repr(hashes))
    runtime = json.loads(remote.execute(code, timeout=120))
    if runtime.get('workflow_verified') is not True:
        raise ValueError(
            'Installed workflow release is missing or does not match the local release; '
            'run pathology_server.py install'
        )
    allocated = [row for row in record['gpu_rows'] if row.split(',')[0].strip() in remote.gpus]
    return {**runtime, 'release': revision, 'allocated_gpu_rows': allocated, 'disk_free_gib': record['disk_free_gib'],
            'process_inventory_checked': record['process_inventory_checked'], 'tmux_checked': record['tmux_checked']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    subs.add_parser('preflight')
    subs.add_parser('install', help='Publish the immutable generic workflow release without restarting the viewer')
    subs.add_parser('start-results', help='Start the private MicroWorld result verification service')
    configure = subs.add_parser('select-runtime', help='Verify and register an existing runtime for MicroWorld only')
    configure.add_argument('python')
    image = subs.add_parser('select-worker-image', help='Register a verified local image for isolated trials')
    image.add_argument('image', help='Content-addressed image ID (sha256:...)')
    run = subs.add_parser('run')
    run.add_argument('--analysis-runtime', action='store_true')
    run.add_argument('--python', help='Use an explicitly verified, task-compatible existing server Python for the worker')
    run.add_argument('script', choices=sorted(UTILITIES))
    run.add_argument('args', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    remote = Remote()
    if args.action == 'preflight':
        print(json.dumps(preflight(remote), indent=2))
    elif args.action == 'install':
        print(json.dumps(install(remote), indent=2))
    elif args.action == 'select-runtime':
        print(json.dumps(select_runtime(remote, args.python), indent=2))
    elif args.action == 'select-worker-image':
        print(json.dumps(select_worker_image(remote, args.image), indent=2))
    elif args.action == 'start-results':
        print(json.dumps(start_results(remote), indent=2))
    else:
        # An interrupted connection must never silently retry model execution.
        runtime = args.python
        if args.analysis_runtime or args.script.startswith('pathology_harness/'):
            runtime = runtime or selected_runtime(remote)
        status = subprocess.call(remote.ssh + [command(remote, args.script, args.args, args.analysis_runtime, runtime)])
        raise SystemExit(status)


if __name__ == '__main__':
    main()
