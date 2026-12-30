"""Prepare, preflight, stage and verify virtual pathology evidence bundles."""
import argparse
import base64
import json
import re
import shutil
import sys
import uuid
from pathlib import Path

from PIL import Image
from store import Store, digest, now, read_json, write_json
from memory import AgentMemory
from remote import Remote
from settings import TASK_SCALES, SERVER_MODE, SETTINGS
import mcp_server

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'pathology_harness'))
from pathology_intake import init_run, verify_run, routing_errors
from pathology_setup import init_preflight, validate_preflight, validate_virtual_metadata
from pathology_virtual import validate_route, validate_source, safe_file


def update_case(run, manifest, state, next_action):
    source = read_json(run/'source_record.json', {})
    metadata = manifest.get('specimen_metadata', {})
    route = manifest['routing']
    content = f'''# Current virtual pathology case

- Run ID: {run.name}
- Case state: {state}
- Requested task: {route.get('task_scale')}, {route.get('analysis_scope')} scope
- Source: virtual slide {source.get('slide_sha256')}
- Analysis prompt: {source.get('prompt_id')}
- Native ROI bounds: {source.get('bounds_level0')}
- Native MPP: {source.get('native_mpp')}
- Organ: {metadata.get('organ', 'Not provided')}
- Stain: {metadata.get('stain', 'Not provided')}
- Physical acquisition QC / objective prompt: not applicable to virtual slides
- Model route: {route.get('decision', 'pending')}
- Compatibility: {route.get('compatibility_rationale', 'Not established')}
- Inference completed: {manifest['inference']['completed']}
- Result provenance: {'verified' if state == 'COMPLETE' else 'pending'}
- Next action: {next_action}
'''
    (run/'CURRENT_CASE.md').write_text(content)
    write_json(run/'case_status.json', dict(run_id=run.name, case_state=state,
               slide_id=source.get('slide_id'), prompt_id=source.get('request_prompt_id',source.get('prompt_id')),
               task_scale=route.get('task_scale'), analysis_scope=route.get('analysis_scope'),
               model_status=route.get('decision', 'pending'), result_verified=False,
               next_action=next_action, updated_at=now()))


def prepare(data_dir, run, task, prompt_id=None, contexts=(), organ=None, stain=None,
            mpp=None, mpp_provenance=None, input_mpp=None):
    if task not in TASK_SCALES:
        raise ValueError('Unknown task scale')
    store = Store(data_dir)
    memory = AgentMemory(store)
    # Latest must come from the running viewer, not a stale file shortcut.
    latest = json.loads(mcp_server.call('get_latest_visual_prompt', {})[0]['text'])
    prompt = store.prompt(prompt_id or latest.get('id',''))
    if prompt.get('selection_cleared') or prompt.get('actor') not in {'user','agent'}:
        raise ValueError('Prepare requires a retained user selection or agent inspection region')
    sid = prompt['slide_id']; meta = store.meta(sid)
    session=memory.session(sid)
    if mpp is not None:
        if list(mpp)!=session['mpp']:
            memory.configure(sid,mpp=mpp,provenance=mpp_provenance)
            session=memory.session(sid)
        elif not mpp_provenance:
            raise ValueError('MPP override requires explicit provenance')
    target_mpp=input_mpp or session['mpp']
    x,y,w,h = store.bounds(sid, prompt['bounds_level0'])
    if w*h > 32_000_000:
        raise ValueError('ROI exceeds bounded native export; use a tiled coverage workflow')
    if run.exists():
        raise ValueError('Run directory already exists; retain existing evidence')
    # Deny incomplete/coarse memory before creating an analysis bundle.
    memory.select(sid,[x,y,w,h],target_mpp)
    if init_run(run) or init_preflight(run):
        raise ValueError('Cannot initialize run bundle')
    receipt=memory.export(sid,[x,y,w,h],target_mpp,run/'memory')
    shutil.copyfile(run/'memory/input.png',run/'native_roi.png')
    with Image.open(run/'native_roi.png') as preview:
        preview.thumbnail((1600,1600));preview.convert('RGB').save(run/'prompt_roi.jpg')
    memory.mosaic(sid).save(run/'overview.jpg')
    request_prompt_id=prompt['id']
    prompt={**prompt,'id':uuid.uuid4().hex,'actor':'agent','request_prompt_id':request_prompt_id,
            'memory_session_id':session['id'],'image_sha256':digest(run/'prompt_roi.jpg')}
    write_json(run/'prompt.json',prompt)
    context_records=[]
    for pid in contexts:
        p=store.prompt(pid)
        if p['slide_id']!=sid or p['selection_cleared']:
            raise ValueError('Context must belong to the same source slide')
        dest=run/'context'/pid;dest.mkdir(parents=True)
        context_receipt=memory.export(sid,p['bounds_level0'],target_mpp,dest/'memory')
        with Image.open(dest/'memory/input.png') as image:
            image.thumbnail((1600,1600));image.convert('RGB').save(dest/'roi.jpg')
        p={**p,'image_sha256':digest(dest/'roi.jpg'),'memory_session_id':session['id']}
        write_json(dest/'prompt.json',p)
        context_records.append({'prompt_id':pid,'bounds_level0':p['bounds_level0'],
                                'image':'context/'+pid+'/roi.jpg','role':'context_only',
                                'memory_receipt':'context/'+pid+'/memory/receipt.json'})
    source_mpp = session['mpp']
    scale_provenance = session['scale_provenance']
    source=dict(source_kind='virtual_slide',slide_id=sid,slide_sha256=sid,
                prompt_id=prompt['id'],prompt_image_sha256=prompt['image_sha256'],
                native_roi_sha256=digest(run/'native_roi.png'),bounds_level0=[x,y,w,h],
                request_prompt_id=request_prompt_id,memory_session_id=session['id'],
                captured_mpp=receipt['output_mpp'],memory_receipt_sha256=digest(run/'memory/receipt.json'),
                slide_dimensions=[meta['width'],meta['height']],native_mpp=source_mpp,
                scale_provenance=scale_provenance,
                retained_source_uri='virtual-slide:sha256:'+sid,
                color_policy='Captured memory only; embedded ICC to sRGB at capture; lossless PNG; no resolution upgrade',
                source_integrity_verified=True,pyramid_readable=True,
                context_records=context_records,provenance=meta['provenance'])
    write_json(run/'source_record.json',source)
    manifest=read_json(run/'pathology_manifest.json')
    manifest['schema_version']=6
    manifest['routing'].update(task_scale=task,analysis_scope='wsi' if task == 'wsi' else 'roi',decision='blocked',compatible=False,
        target_labels=[],actual_output_labels=[],training_domain='',validation_domain='',
        compatibility_rationale='Compatible task head and exact labels have not yet been established.',
        limitations='This development reference is not independent held-out validation.')
    manifest['acquisition_qc']={'source_kind':'virtual_slide','required':False}
    manifest['specimen_metadata']={'organ':organ,'stain':stain}
    manifest['artifacts'].update(source_asset='native_roi.png',source_record='source_record.json',
                                 prompt='prompt.json',prompt_image='prompt_roi.jpg',overview='overview.jpg',
                                 memory_receipt='memory/receipt.json')
    for i,c in enumerate(context_records):manifest['artifacts']['context_'+str(i)]=c['image']
    for i,c in enumerate(context_records):manifest['artifacts']['context_prompt_'+str(i)]='context/'+c['prompt_id']+'/prompt.json'
    metadata_errors=validate_virtual_metadata(manifest['specimen_metadata'])
    manifest['quality_checks']={'overlay_qc_passed':False}
    write_json(run/'pathology_manifest.json',manifest)
    preflight=read_json(run/'preflight.json')
    state='WAITING_USER' if metadata_errors else 'ACTIVE'
    preflight.update(source_kind='virtual_slide',case_state=state,
        source={'prompt_id':prompt['id'],'slide_sha256':sid,'native_roi_sha256':source['native_roi_sha256'],'native_roi_exported':True,
                'remote_input_digest_verified':False})
    preflight['mcp'].update(live_ui_url=mcp_server.BASE_URL,effective_url=mcp_server.BASE_URL,
                            reachable=True,selected_roi_available=True)
    next_action='Ask only for missing organ/stain metadata.' if metadata_errors else 'Select a compatible model and explicit supported labels before inference.'
    preflight['recovery']['next_action']=next_action
    write_json(run/'preflight.json',preflight)
    update_case(run,manifest,state,next_action)
    return {'run_id':run.name,'source_errors':validate_source(source),'metadata_errors':metadata_errors,'case_state':state}


def set_metadata(run,organ=None,stain=None):
    manifest=read_json(run/'pathology_manifest.json')
    if manifest.get('acquisition_qc',{}).get('source_kind')!='virtual_slide':
        raise ValueError('Virtual metadata command requires a virtual source')
    metadata=manifest.setdefault('specimen_metadata',{})
    previous=metadata.copy()
    for key,value in (('organ',organ),('stain',stain)):
        if value is not None:metadata[key]=value
    errors=validate_virtual_metadata(metadata)
    if metadata!=previous and manifest['routing'].get('compatible') is True:
        manifest.setdefault('routing_history',[]).append(manifest['routing'].copy())
        manifest['routing'].update(decision='blocked',compatible=False,
            compatibility_rationale='Organ/stain metadata changed; re-evaluate model compatibility.',
            next_action='Re-evaluate model compatibility with the updated organ/stain metadata.')
    write_json(run/'pathology_manifest.json',manifest)
    p=read_json(run/'preflight.json')
    p.update(case_state='WAITING_USER' if errors else 'ACTIVE',completed=False)
    next_action='Ask only for missing organ/stain metadata.' if errors else manifest['routing'].get('next_action','Select a compatible model for the requested labels.')
    p['recovery']['next_action']=next_action
    write_json(run/'preflight.json',p);update_case(run,manifest,p['case_state'],next_action)
    return {'metadata_errors':errors,'case_state':p['case_state']}


def remote_preflight(run):
    remote=Remote();record=remote.preflight()
    # Keep private allocation numbers, connection values and absolute runtime paths out of artifacts.
    available=[]
    for row in record['gpu_rows']:
        parts=[x.strip() for x in row.split(',')]
        if len(parts)==4 and parts[0] in remote.gpus:
            available.append(int(parts[1])>=12000 and int(parts[3])<10)
    portable=dict(runtime=record['runtime'],allocated_gpu_headroom_available=any(available),
                  process_inventory_checked=record['process_inventory_checked'],
                  tmux_checked=record['tmux_checked'],storage_checked=True,checked_at=now())
    write_json(run/'server_preflight.json',portable)
    p=read_json(run/'preflight.json')
    p['runtime'].update(documented_environment='existing documented server runtime',executable='documented-python',
                        imports_passed=record['runtime']['imports_passed'],version=record['runtime']['python'])
    p['gpu'].update(status='ready' if any(available) else 'busy',device='allocated-server-gpu',safe_to_run=any(available))
    p['recovery']['attempts'].append('Verified documented remote imports/CUDA, storage, GPU headroom, processes and tmux; no jobs interrupted.')
    write_json(run/'preflight.json',p)
    manifest=read_json(run/'pathology_manifest.json')
    manifest['artifacts']['server_preflight']='server_preflight.json'
    manifest['runtime'].update(verified=record['runtime']['imports_passed'] and record['runtime']['cuda_available'],
                               name='documented server runtime',version=p['runtime']['version'])
    write_json(run/'pathology_manifest.json',manifest)
    return portable


def stage(run):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',run.name):
        raise ValueError('Invalid portable run ID')
    source=read_json(run/'source_record.json');errors=validate_source(source)
    if errors:raise ValueError('; '.join(errors))
    if digest(run/'native_roi.png')!=source['native_roi_sha256']:
        raise ValueError('Native input digest changed before transfer')
    memory_names=[]
    if source.get('memory_session_id'):
        from pathology_memory import verify_bundle
        receipts=['memory/receipt.json']+[c['memory_receipt'] for c in source.get('context_records',[])]
        for name in receipts:
            receipt_path=safe_file(run,name)
            if receipt_path is None:raise ValueError('Missing memory receipt')
            receipt=verify_bundle(receipt_path,source['slide_sha256'],source['memory_session_id'])
            memory_names.append(name)
            memory_names.append(str((receipt_path.parent/receipt['input_file']).relative_to(run.resolve())))
            memory_names.extend(str((receipt_path.parent/c['image_file']).relative_to(run.resolve())) for c in receipt['captures'])
    if SERVER_MODE:
        canonical = Path(SETTINGS['server_workspace'])/'runs/virtual_viewer'/run.name
        if run.resolve() != canonical.resolve():
            raise ValueError('Server runs must live in the canonical runs/virtual_viewer directory')
        names = ['native_roi.png','source_record.json','prompt_roi.jpg','overview.jpg']
        names += [c['image'] for c in source.get('context_records', [])]
        names += memory_names
        verified = {}
        for name in names:
            path = safe_file(run, name)
            if path is None: raise ValueError('Missing retained input: ' + name)
            verified[name] = digest(path)
        record = dict(run_id=run.name, mode='server_local', bytes_transferred=0,
                      input_digest_verified=True, verified_artifacts=verified)
        write_json(run/'transfer_receipt.json',record)
        p=read_json(run/'preflight.json');p['source']['remote_input_digest_verified']=True
        p['recovery']['attempts'].append('Verified server-local input files in place; no input transfer.')
        write_json(run/'preflight.json',p)
        manifest=read_json(run/'pathology_manifest.json')
        manifest['artifacts']['transfer_receipt']='transfer_receipt.json'
        write_json(run/'pathology_manifest.json',manifest)
        return record
    payload={}
    for name in ['native_roi.png','source_record.json','prompt_roi.jpg','overview.jpg',*memory_names]:
        path=run/name
        if path.stat().st_size>64*1024**2:raise ValueError('Input exceeds bounded transfer size')
        payload[name]={'sha256':digest(path),'data':base64.b64encode(path.read_bytes()).decode()}
    for context in source.get('context_records',[]):
        name=context['image'];path=safe_file(run,name)
        if path is None or path.stat().st_size>64*1024**2:raise ValueError('Invalid or oversized context image')
        payload[name]={'sha256':digest(path),'data':base64.b64encode(path.read_bytes()).decode()}
    if sum(len(item['data']) for item in payload.values())>90*1024**2:
        raise ValueError('Combined input exceeds bounded transfer size')
    code='''import json,base64,hashlib,os,tempfile
from pathlib import Path
payload=PAYLOAD
folder=Path('runs/virtual_viewer')/RUN_ID
folder.mkdir(parents=True,exist_ok=True)
verified={}
for name,item in payload.items():
 data=base64.b64decode(item['data']);assert hashlib.sha256(data).hexdigest()==item['sha256']
 path=folder/name;path.parent.mkdir(parents=True,exist_ok=True)
 if path.exists():
  assert hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256'], 'Existing remote artifact differs'
 else:
  # Publish only a complete file. Interrupted transfers never leave a partial
  # final artifact that would collide with an otherwise safe retry.
  fd,tmp=tempfile.mkstemp(prefix='.transfer-',dir=path.parent)
  try:
   with os.fdopen(fd,'wb') as f:f.write(data)
   try:os.link(tmp,path)
   except FileExistsError:assert hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256']
  finally:os.unlink(tmp)
 verified[name]=hashlib.sha256(path.read_bytes()).hexdigest()
print(json.dumps({'run_id':RUN_ID,'verified_artifacts':verified,'input_digest_verified':True}))
'''.replace('PAYLOAD',repr(payload)).replace('RUN_ID',repr(run.name))
    record=json.loads(Remote().execute(code,timeout=600))
    if record.get('run_id') != run.name or record.get('verified_artifacts') != {k:v['sha256'] for k,v in payload.items()}:
        raise ValueError('Remote input digest mismatch')
    write_json(run/'transfer_receipt.json',record)
    p=read_json(run/'preflight.json');p['source']['remote_input_digest_verified']=True
    p['recovery']['attempts'].append('Staged bounded native ROI and context; every transmitted artifact hash verified remotely.')
    write_json(run/'preflight.json',p)
    manifest=read_json(run/'pathology_manifest.json')
    manifest['artifacts']['transfer_receipt']='transfer_receipt.json'
    write_json(run/'pathology_manifest.json',manifest)
    return record


def set_route(run, route):
    manifest=read_json(run/'pathology_manifest.json')
    review_errors = routing_errors(route, virtual=True)
    if review_errors:
        raise ValueError('; '.join(review_errors))
    errors=validate_route(route)+validate_virtual_metadata(manifest.get('specimen_metadata'))
    if route.get('decision')!='blocked' and errors:
        raise ValueError('; '.join(errors))
    manifest['routing']=route
    write_json(run/'pathology_manifest.json',manifest)
    next_action=route.get('next_action','Run the declared model and record any limitations.')
    p=read_json(run/'preflight.json');p['recovery']['next_action']=next_action
    if route.get('decision')=='blocked':p['completed']=False
    write_json(run/'preflight.json',p)
    update_case(run,manifest,p['case_state'],next_action)
    return {'decision':route['decision'],'execution_permitted':not errors,'unmet_conditions':errors}


def seal(run):
    manifest=read_json(run/'pathology_manifest.json')
    manifest['artifact_sha256']={}
    for key,name in manifest['artifacts'].items():
        path=(run/name).resolve() if name else None
        if path and path.is_relative_to(run.resolve()) and path.is_file():manifest['artifact_sha256'][key]=digest(path)
    write_json(run/'pathology_manifest.json',manifest)
    passed=verify_run(run)==0
    if passed:
        update_case(run,manifest,'COMPLETE','Review the result and the improvement assessment.')
        record=read_json(run/'case_status.json')
        record['result_verified']=True
        write_json(run/'case_status.json',record)
    else:
        # Clear status if evidence fails re-verification.
        p=read_json(run/'preflight.json')
        state=p.get('case_state','ACTIVE')
        update_case(run,manifest,state if state in {'ACTIVE','QUEUED','WAITING_USER'} else 'ACTIVE',
                    p.get('recovery',{}).get('next_action','Resolve acquisition or provenance errors.'))
    return passed


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir',required=True,type=Path)
    sub=parser.add_subparsers(dest='command',required=True)
    prep=sub.add_parser('prepare');prep.add_argument('--data-dir',required=True,type=Path)
    prep.add_argument('--prompt-id');prep.add_argument('--task',choices=list(TASK_SCALES),required=True)
    prep.add_argument('--context-id',action='append',default=[]);prep.add_argument('--organ');prep.add_argument('--stain')
    prep.add_argument('--mpp', type=float, nargs=2, metavar=('X', 'Y'))
    prep.add_argument('--mpp-provenance')
    prep.add_argument('--input-mpp',type=float,nargs=2,help='Export captured pixels at this model input scale; never finer than memory')
    metadata=sub.add_parser('metadata');metadata.add_argument('--organ');metadata.add_argument('--stain')
    sub.add_parser('preflight');sub.add_parser('stage');sub.add_parser('verify');sub.add_parser('collect')
    route=sub.add_parser('route');route.add_argument('record',type=Path)
    args=parser.parse_args();run=args.run_dir.resolve()
    if args.command=='prepare':result=prepare(args.data_dir,run,args.task,args.prompt_id,args.context_id,args.organ,args.stain,args.mpp,args.mpp_provenance,args.input_mpp)
    elif args.command=='metadata':result=set_metadata(run,args.organ,args.stain)
    elif args.command=='preflight':result=remote_preflight(run)
    elif args.command=='stage':result=stage(run)
    elif args.command=='route':result=set_route(run,read_json(args.record))
    elif args.command=='collect':
        from collect import collect
        result=collect(run)
    else:
        raise SystemExit(0 if seal(run) else 1)
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
