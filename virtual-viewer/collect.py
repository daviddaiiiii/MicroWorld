"""Collect existing pathology-runner outputs after model-specific execution.

This module does not select a model or invent preprocessing. The existing runner
must produce the portable result contract documented in README.md.
"""
import base64
import hashlib
import json
import re
import os
from pathlib import Path
from settings import SERVER_MODE

from remote import Remote
from store import read_json, write_json


def collect(run):
    # Imported lazily because pipeline owns routing and case transitions.
    from pipeline import seal, update_case, validate_route, validate_preflight, validate_virtual_metadata
    from pathology_virtual import validate_execution, validate_source, sha256
    manifest=read_json(run/'pathology_manifest.json')
    source=read_json(run/'source_record.json')
    preflight=read_json(run/'preflight.json')
    route=manifest['routing']
    errors=validate_source(source)+validate_route(route)+validate_virtual_metadata(manifest.get('specimen_metadata'))
    errors+=validate_preflight(preflight,require_completed=True)
    binding=preflight.get('source',{})
    if preflight.get('source_kind')!='virtual_slide' or not isinstance(binding,dict) or any(binding.get(k)!=source.get(k) for k in ('prompt_id','slide_sha256','native_roi_sha256')):
        errors.append('Completed preflight must identify this exact virtual input')
    native=run/manifest['artifacts']['source_asset']
    if not native.resolve().is_relative_to(run.resolve()) or not native.is_file() or sha256(native)!=source.get('native_roi_sha256'):
        errors.append('Retained native input changed before result collection')
    if errors:raise ValueError('; '.join(errors))
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',run.name):raise ValueError('Invalid run ID')
    dest=run/'model_result'
    captured_run=manifest.get('schema_version',0)>=6
    if (captured_run and manifest.get('inference',{}).get('completed')) or dest.exists():
        raise ValueError('Model result already retained; use a new run for a new execution')
    code='''import base64,hashlib,json
from pathlib import Path
root=Path.cwd().resolve()
folder=root/'runs/virtual_viewer'/RUN_ID
out=(folder/'output').resolve()
assert out.is_relative_to(folder.resolve())
result=json.loads((out/'result.json').read_text())
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for block in iter(lambda:f.read(8*1024**2),b''):h.update(block)
 return h.hexdigest()
checkpoint=(root/result['checkpoint']).resolve()
assert not Path(result['checkpoint']).is_absolute() and '..' not in Path(result['checkpoint']).parts
assert any(checkpoint.is_relative_to(base.resolve()) for base in [root,root/'models',root/'benchmark_results',root/'benchmarks'])
assert sha(checkpoint)==result['checkpoint_sha256']
assert sha(folder/'native_roi.png')==result['native_roi_sha256']
files={};total=0
for key in ['scale_matched_input','prediction','overlay','result']:
 name='result.json' if key=='result' else result['outputs'][key]
 assert isinstance(name,str) and Path(name).name==name
 path=(out/name).resolve();assert path.is_relative_to(out)
 total+=path.stat().st_size
 if LOCAL_MODE:
  files[key]={'name':name,'sha256':sha(path)}
 else:
  assert total<=64*1024**2
  data=path.read_bytes()
  files[key]={'name':name,'sha256':hashlib.sha256(data).hexdigest(),'data':base64.b64encode(data).decode()}
print(json.dumps({'result':result,'files':files,'checkpoint_verified':True}))
'''.replace('RUN_ID',repr(run.name)).replace('LOCAL_MODE',repr(SERVER_MODE))
    remote=Remote()
    response=json.loads(remote.execute(code))
    if response.get('checkpoint_verified') is not True:raise ValueError('Remote checkpoint verification missing')
    result=response['result']
    if captured_run:
        if not SERVER_MODE:raise ValueError('Memory model collection must run on the server')
        from pathology_memory import verify_memory
        from pathology_method_gate import read
        frozen=read(run/'method_plan.frozen.json')
        manifest['method_plan_sha256']=frozen['plan_sha256']
        manifest['routing'].setdefault('requested_endpoints',[e['requested_finding'] for e in frozen['plan']['endpoints']])
        manifest['artifacts']['memory_worker']='output/memory_worker.json'
        memory_errors=verify_memory(run,manifest,source,result)
        if memory_errors:raise ValueError('; '.join(memory_errors))
    errors=validate_execution(result,source)
    if errors:raise ValueError('; '.join(errors))
    for key in ('prompt_id','slide_sha256','native_roi_sha256'):
        if result.get(key)!=source[key]:raise ValueError('Result source mismatch: '+key)
    for key in ('actual_output_labels','training_domain'):
        if result.get(key)!=route[key]:raise ValueError('Result route mismatch: '+key)
    if result.get('checkpoint_sha256')!=preflight['checkpoint']['sha256'] or result.get('checkpoint')!=preflight['checkpoint']['path']:
        raise ValueError('Result checkpoint does not match completed preflight')
    if result.get('completed') is not True or not result.get('preprocessing') or not result.get('model'):
        raise ValueError('Result requires completed inference, model identity and preprocessing')
    # Prevent copying local handoff values into returned evidence.
    serialized=json.dumps(result)
    if remote.redact(serialized)!=serialized:raise ValueError('Result contains private handoff values; use portable paths')
    decoded={};names=set()
    for key,item in response['files'].items():
        name=item['name']
        if not re.fullmatch(r'[A-Za-z0-9_.-]+',name) or name in {'.','..'} or name in names:
            raise ValueError('Invalid or duplicate result file name')
        names.add(name)
        if SERVER_MODE:
            data=(Path(remote.workspace)/'runs/virtual_viewer'/run.name/'output'/name)
            if not data.resolve().is_relative_to((run/'output').resolve()) or sha256(data)!=item['sha256']:
                raise ValueError('Server output digest or path mismatch')
        else:
            data=base64.b64decode(item['data'],validate=True)
            if hashlib.sha256(data).hexdigest()!=item['sha256']:raise ValueError('Returned output digest mismatch')
        decoded[key]=(name,data)
    if set(decoded)!={'scale_matched_input','prediction','overlay','result'}:raise ValueError('Missing model outputs')
    if json.loads(decoded['result'][1].read_text() if SERVER_MODE else decoded['result'][1])!=result:raise ValueError('Result record and artifact differ')
    if not captured_run:
        dest.mkdir()
    for key,(name,data) in decoded.items():
        if captured_run:
            manifest['artifacts'][key]='output/'+name
        else:
            if SERVER_MODE:
                os.link(data,dest/name)
            else:
                (dest/name).write_bytes(data)
            manifest['artifacts'][key]='model_result/'+name
    manifest['artifacts']['execution_record']=manifest['artifacts']['result']
    manifest['inference']={key:result[key] for key in
                           ('completed','model','checkpoint','checkpoint_sha256','training_domain','actual_output_labels')}
    manifest['quality_checks']['overlay_qc_passed']=False
    manifest.pop('overlay_review',None)
    write_json(run/'pathology_manifest.json',manifest)
    update_case(run,manifest,'ACTIVE','Review output quality and record any improvement steps.')
    response={'run_id':run.name,'inference_completed':True}
    if manifest.get('schema_version',0)>=6:
        response['result_verified']=seal(run)
    return response
