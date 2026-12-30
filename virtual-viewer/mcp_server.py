#!/usr/bin/env python3
"""Small stdio MCP bridge to the running virtual viewer through a private loopback connection (no hardware tools)."""
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from settings import TASK_SCALES, SERVER_MODE, viewer_agent_url
STORAGE = os.environ.get('MICROWORLD_VIRTUAL_STORAGE')
if STORAGE not in {None, 'local', 'server'}:
    raise RuntimeError('Choose local or server virtual storage')
DEFAULT_URL = viewer_agent_url().rstrip('/')
if STORAGE == 'server' and not SERVER_MODE:
    DEFAULT_URL += '/server'
BASE_URL = (os.environ.get('MICROWORLD_VIRTUAL_AGENT_URL') or DEFAULT_URL).rstrip('/')
parts = urlsplit(BASE_URL)
if (parts.scheme != 'http' or parts.hostname not in {'localhost', '127.0.0.1', '::1'} or
        parts.username or parts.password or parts.query or parts.fragment or parts.path not in {'', '/server'}):
    raise RuntimeError('Virtual viewer bridge must connect to a private loopback agent service')

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
_workspace_checked = False
SID = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
BOUNDS = {'type': 'array', 'items': {'type': 'number'}, 'minItems': 4, 'maxItems': 4,
          'description': '[x,y,width,height] in level-0 source pixels'}


def tool(name, description, properties=None, required=None):
    return dict(name=name, description=description,
                inputSchema=dict(type='object', properties=properties or {},
                                 required=required or [], additionalProperties=False))


TOOLS = [
    tool('get_viewer_health', 'Identify the connected virtual workspace and confirm its storage location before selecting a slide.'),
    tool('list_virtual_slides', 'List retained slides and the user’s active slide.'),
    tool('get_slide_metadata', 'Get source digest, pyramid, MPP (null if unknown), and provenance.', {'slide_id': SID}, ['slide_id']),
    tool('get_latest_visual_prompt', 'Read the active slide’s latest USER selection with retained ROI and overview images. A cleared selection must never fall back to an older one.'),
    tool('get_visual_prompt', 'Read a specific immutable prompt and its image evidence.', {'prompt_id': {'type':'string','pattern':'^[a-f0-9]{32}$'}}, ['prompt_id']),
    tool('get_slide_overview', 'See a bounded whole-slide overview. Overview pixels are not a full-resolution WSI analysis.', {'slide_id': SID}, ['slide_id']),
    tool('get_slide_region', 'Read a bounded region without moving either viewport. Use returned effective MPP and source coordinates.', {'slide_id':SID,'bounds':BOUNDS,'max_size':{'type':'integer','minimum':64,'maximum':2048}}, ['slide_id','bounds']),
    tool('get_agent_viewport', 'Read the independent agent viewport.', {'slide_id':SID}, ['slide_id']),
    tool('set_agent_viewport', 'Pan/zoom the agent lens to level-0 bounds and return its image. The user moves only when Follow agent is enabled.', {'slide_id':SID,'bounds':BOUNDS}, ['slide_id','bounds']),
    tool('freeze_virtual_prompt', 'Retain an agent candidate ROI as immutable evidence. Does not overwrite the user selection or establish pathology QC.', {'slide_id':SID,'bounds':BOUNDS,'note':{'type':'string','maxLength':4000}}, ['slide_id','bounds']),
    tool('list_roi_history', 'List user and agent retained ROI snapshots for this slide.', {'slide_id':SID}, ['slide_id']),
    tool('list_annotation_layers', 'List supplied annotation layers and their provenance; labels are dataset records, not agent findings.', {'slide_id':SID}, ['slide_id']),
    tool('get_pathology_status', 'Get analysis cases, missing model/QC steps and whether the output provenance is verified. Cases are explicitly matched to the current user selection.', {'slide_id':SID}, ['slide_id']),
]

# Navigation never exposes unrecorded pixels. Old names remain as safe aliases
# so an already-connected client cannot bypass memory through a cached schema.
TOOLS += [
    tool('configure_agent_camera','Select the virtual objective or record missing source MPP before capture.',
         {'slide_id':SID,'objective':{'type':'number','enum':[2.5,5,10,20,40,60]},'mpp':{'type':'array','items':{'type':'number'},'minItems':2,'maxItems':2},'provenance':{'type':'string'}},['slide_id']),
    tool('move_agent_stage','Move the calibrated FOV without returning unseen image pixels.',
         {'slide_id':SID,'center':{'type':'array','items':{'type':'number'},'minItems':2,'maxItems':2},'seed':{'type':'integer'}},['slide_id']),
    tool('capture_agent_field','Capture the current FOV into immutable Agent Memory, then return its pixels.',{'slide_id':SID},['slide_id']),
    tool('get_agent_memory','Read saved captures, camera calibration, scan progress and coverage.',{'slide_id':SID},['slide_id']),
    tool('clear_agent_memory','Clear active Agent Memory for this slide by starting a fresh capture session. The user selection and prior evidence bundles are preserved.',{'slide_id':SID},['slide_id']),
    tool('plan_agent_scan','Plan ROI plus context or whole-slide coverage before acquisition; returns no new pixels.',
         {'slide_id':SID,'task':{'type':'string','enum':list(TASK_SCALES)},'bounds':BOUNDS,
          'margin_um':{'type':'number','minimum':0},'overlap':{'type':'number','minimum':0,'maximum':.5},
          'interval':{'type':'number','minimum':.1,'maximum':10},'required_mpp':{'type':'array','items':{'type':'number'},'minItems':2,'maxItems':2},'reason':{'type':'string'}},['slide_id','task','reason']),
    tool('control_agent_scan','Start, pause, resume or cancel a retained scan job.',
         {'slide_id':SID,'action':{'type':'string','enum':['start','pause','resume','cancel']}},['slide_id','action']),
]
for definition in TOOLS:
    name=definition['name']
    if name in ('get_latest_visual_prompt','get_visual_prompt'): definition['description']='Read selection geometry only. Capture its pixels into Agent Memory before viewing or analysis.'
    if name=='get_slide_overview': definition['description']='Show captured memory mosaic; unseen slide areas are blank.'
    if name=='get_slide_region': definition['description']='Read only previously captured pixels at available resolution; uncaptured regions are rejected.'
    if name=='set_agent_viewport': definition['description']='Move calibrated FOV to the center of requested bounds; no uncaptured pixels returned.'
    if name=='freeze_virtual_prompt':
        definition['description']='Retain acquisition geometry from captured memory. No diagnostic notes, scores, rankings, or pathology selection; those require verified model inference.'
        definition['inputSchema']['properties'].pop('note',None)


def fetch(path, data=None):
    req = urllib.request.Request(BASE_URL + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type':'application/json','X-OpenMHS-Client':'virtual-viewer'})
    with HTTP.open(req, timeout=60) as response:
        raw = response.read()
        if response.headers.get_content_type() == 'application/json':
            return json.loads(raw)
        return raw, dict(response.headers)


def text(value):
    return {'type':'text', 'text':json.dumps(value, indent=2)}


def image(path, data=None):
    raw, headers = fetch(path, data)
    blocks = []
    info = next((v for k,v in headers.items() if k.lower() == 'x-region-metadata'), None)
    if info:
        blocks.append(text(json.loads(info)))
    content_type=next((v for k,v in headers.items() if k.lower()=='content-type'),'image/jpeg').split(';')[0]
    blocks.append({'type':'image', 'mimeType':content_type, 'data':base64.b64encode(raw).decode()})
    return blocks




def workspace_health():
    global _workspace_checked
    health = fetch('/api/health')
    if (health.get('status') != 'ready' or health.get('source_kind') != 'virtual_slide' or
            health.get('hardware_control') is not False or
            (STORAGE and health.get('storage_location') != STORAGE)):
        raise RuntimeError('The selected virtual workspace is unavailable or does not match the pinned storage.')
    _workspace_checked = True
    return health


def call(name, args):
    schema = next((t['inputSchema'] for t in TOOLS if t['name']==name), None)
    if not schema:
        raise ValueError('Unknown tool')
    if not isinstance(args, dict) or set(args)-set(schema['properties']) or set(schema['required'])-set(args):
        raise ValueError('Unexpected or missing tool arguments')
    for key in ('slide_id','prompt_id'):
        if key in args:
            value=args[key]; length=64 if key=='slide_id' else 32
            if not isinstance(value,str) or len(value)!=length or any(c not in '0123456789abcdef' for c in value):
                raise ValueError('Invalid identifier')
    if name == 'get_viewer_health': return [text(workspace_health())]
    if STORAGE and not _workspace_checked: workspace_health()
    sid = args.get('slide_id')
    prefix = f'/api/agent/slides/{sid}'
    if name=='list_virtual_slides': return [text(fetch('/api/agent/slides'))]
    if name=='get_slide_metadata': return [text(fetch(prefix))]
    if name=='get_latest_visual_prompt': return [text(fetch('/api/agent/prompts/latest'))]
    if name=='get_visual_prompt': return [text(fetch('/api/agent/prompts/'+args['prompt_id']))]
    if name=='get_slide_overview': return [text(fetch(prefix))]+image(prefix+'/mosaic.jpg')
    if name=='get_slide_region': return image(prefix+'/region', {k:v for k,v in args.items() if k!='slide_id'})
    if name in ('get_agent_viewport','get_agent_memory'): return [text(fetch(prefix+'/memory'))]
    if name=='set_agent_viewport':
        x,y,w,h=args['bounds']
        return [text(fetch(prefix+'/move', {'center':[x+w/2,y+h/2]}))]
    if name=='freeze_virtual_prompt':
        if set(args)-{'slide_id','bounds'}:
            raise ValueError('Agent prompts accept acquisition geometry only')
        return [text(fetch(prefix+'/selection', {'bounds':args['bounds']}))]
    if name=='list_roi_history': return [text(fetch(prefix+'/history'))]
    if name=='get_pathology_status': return [text(fetch(prefix+'/analysis'))]
    if name=='list_annotation_layers':
        return [text({'layers':[], 'reason':'Dataset annotations are human reference data; they do not grant agent observation access.'})]
    if name=='configure_agent_camera': return [text(fetch(prefix+'/memory',{k:v for k,v in args.items() if k!='slide_id'}))]
    if name=='move_agent_stage': return [text(fetch(prefix+'/move',{k:v for k,v in args.items() if k!='slide_id'}))]
    if name=='capture_agent_field':
        record=fetch(prefix+'/capture',{})
        return [text(record)]+image(prefix+'/captures/'+record['id']+'.png')
    if name=='plan_agent_scan': return [text(fetch(prefix+'/scan',{k:v for k,v in args.items() if k!='slide_id'}))]
    if name=='clear_agent_memory': return [text(fetch(prefix+'/memory/clear',{}))]
    if name=='control_agent_scan': return [text(fetch(prefix+'/scan/'+args['action'],{}))]
    raise ValueError('Unknown tool')


def main():
    for line in sys.stdin:
        message = None
        try:
            message=json.loads(line)
            if not isinstance(message,dict): raise ValueError('Expected JSON-RPC object')
            if 'id' not in message: continue
            method=message.get('method');params=message.get('params',{})
            if method=='initialize':
                result={'protocolVersion':'2024-11-05','capabilities':{'tools':{}},
                        'serverInfo':{'name':'microworld-virtual-viewer','version':'0.2.0'},
                        'instructions':f"MicroWorld virtual storage: {STORAGE or 'explicit endpoint'}. Load pathology_harness/harness.py --source virtual_slide and read pathology_harness/virtual_scanning.md. For benchmarks use pathology_harness/benchmark_sessions.py. Check get_viewer_health and list_virtual_slides for metadata. Run mandatory task intake before specimen pixels or selecting regions. Calibrated camera and captured Agent Memory only. Record compatible model selection, verify execution and report scope and limitations."}
            elif method=='tools/list': result={'tools':TOOLS}
            elif method=='tools/call':
                try: result={'content':call(params['name'],params.get('arguments',{}))}
                except Exception as exc: result={'isError':True,'content':[text({'error':str(exc)})]}
            elif method=='ping': result={}
            else:
                print(json.dumps({'jsonrpc':'2.0','id':message['id'],'error':{'code':-32601,'message':'Method not found'}}),flush=True);continue
            response={'jsonrpc':'2.0','id':message['id'],'result':result}
        except Exception as exc:
            response={'jsonrpc':'2.0','id':message.get('id') if isinstance(message,dict) else None,
                      'error':{'code':-32700,'message':str(exc)}}
        print(json.dumps(response),flush=True)


if __name__=='__main__': main()
