"""Linux integration test: actual kernel denial, with synthetic pixels only."""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from PIL import Image
from app import create_app


@unittest.skipUnless(platform.system()=='Linux','Landlock is Linux-only; execute on server')
class WorkerTests(unittest.TestCase):
    def test_runtime_can_read_memory_and_declared_model_root_but_not_originals_or_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);original=root/'original.png';Image.new('RGB',(40,30),(30,70,110)).save(original)
            app=create_app(root/'data');sid=app.store.ingest(original)['id']
            app.memory.configure(sid,mpp=[.5,.5],provenance='Synthetic isolation fixture')
            method_run=root/'method';method_run.mkdir()
            app.memory.capture(sid);bundle=method_run/'bundle'
            app.memory.export(sid,[0,0,40,30],[.5,.5],bundle)
            (bundle/'not-in-receipt.txt').write_text('Not acquired')
            model_root=root/'model_code';model_root.mkdir()
            (model_root/'trusted_model_code.py').write_text('def configured_value(): return "declared root"\n')
            adapter=root/'adapter.py'
            adapter.write_text('''import argparse,json,socket,subprocess,sys
from pathlib import Path
from PIL import Image
from trusted_model_code import configured_value
p=argparse.ArgumentParser();p.add_argument('--memory-input');p.add_argument('--memory-receipt');p.add_argument('--output');p.add_argument('--original');p.add_argument('--extra');p.add_argument('--torch',action='store_true');p.add_argument('--cuda',action='store_true');a=p.parse_args()
assert Image.open(a.memory_input).getpixel((0,0))==(30,70,110)
assert configured_value()=='declared root'
for filename in (a.original,a.extra):
 try:Path(filename).read_bytes()
 except PermissionError:pass
 else:raise AssertionError('Unacquired file was readable')
try:socket.socket()
except PermissionError:pass
else:raise AssertionError('Network socket was permitted')
child=subprocess.run([sys.executable,'-c','from pathlib import Path; Path('+repr(a.original)+').read_bytes()'],capture_output=True)
assert child.returncode!=0 and b'PermissionError' in child.stderr
if a.torch:
 import torch
 assert (torch.tensor([1.,2.])+1).tolist()==[2.,3.]
 if a.cuda:assert (torch.tensor([1.,2.],device='cuda')+1).cpu().tolist()==[2.,3.]
Path(a.output,'checks.json').write_text(json.dumps({'memory_read':True,'declared_model_root_read':True,'original_denied':True,'unlisted_bundle_file_denied':True,'network_denied':True,'child_denied':True,'torch':a.torch}))
''')
            # Synthetic method evidence tests the same mandatory experiment preflight.
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tests'))
            from test_pathology_method_gate import fixture, evidence, route_fixture
            import pathology_method_gate as gate
            registry=root/'synthetic_registry.jsonl'
            registry.touch()
            plan,_=fixture(method_run,registry)
            weights=method_run/'synthetic.pth';weights.write_bytes(b'synthetic isolation fixture, not a pathology model')
            plan['inference_model']={'path':'synthetic.pth','sha256':gate.filehash(weights)}
            (method_run/'adapter.py').write_bytes(adapter.read_bytes())
            plan.update(source_digest=sid,inference_adapter={'path':'adapter.py','sha256':gate.filehash(adapter)})
            request=gate.read(method_run/'task_request.json');request['source_digest']=sid
            plan['task_intake']=evidence(method_run,'task_request.json',request)
            (method_run/'method_plan.frozen.json').unlink()
            route_fixture(method_run, plan)
            evidence(method_run,'plan.json',plan)
            gate.freeze(method_run,method_run/'plan.json',registry)
            command=[os.environ.get('MEMORY_TEST_PYTHON',sys.executable),str(Path(__file__).with_name('memory_worker.py')),
                     '--bundle',str(bundle),'--method-run',str(method_run),'--adapter',str(adapter),'--output',str(method_run/'output'),
                     '--model-root',str(model_root),'--model-asset',str(weights),
                     '--','--original',str(original),'--extra',str(bundle/'not-in-receipt.txt')]
            if os.environ.get('MEMORY_TEST_TORCH'):command.append('--torch')
            if os.environ.get('MEMORY_TEST_CUDA'):
                command.insert(command.index('--'),'--cuda');command.append('--cuda')
            result=subprocess.run(command,capture_output=True,text=True,timeout=60,
                                  env={**os.environ,'OPENMHS_FAILURE_REGISTRY':str(registry)})
            self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
            self.assertTrue(json.loads((method_run/'output/memory_worker.json').read_text())['completed'])
            self.assertTrue(all(json.loads((method_run/'output/checks.json').read_text()).values()) if os.environ.get('MEMORY_TEST_TORCH') else (method_run/'output/checks.json').is_file())
            from pathology_method_gate import verify_result
            result_ref={'path':'output/checks.json','sha256':gate.filehash(method_run/'output/checks.json')}
            worker_ref={'path':'output/memory_worker.json','sha256':gate.filehash(method_run/'output/memory_worker.json')}
            self.assertEqual(verify_result(method_run,result_ref,worker_ref,registry)['status'],'INFERENCE_BOUND')


if __name__=='__main__':unittest.main()
