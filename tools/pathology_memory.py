"""Verify acquired pixels, exact coverage and model-scale limits for virtual runs."""
import hashlib
import json
import math
from pathlib import Path


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(8<<20),b''): h.update(block)
    return h.hexdigest()


def safe(root, relative):
    if not isinstance(relative,str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
        raise ValueError('Unsafe memory artifact path')
    target=(root/relative).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file(): raise ValueError('Missing memory artifact')
    return target


def positive(values):
    return isinstance(values,list) and len(values)==2 and all(type(v) in (int,float) and math.isfinite(v) and v>0 for v in values)


def holes(target, rectangles):
    remaining=[target]
    for a,b,w,h in rectangles:
        pieces=[]
        for x,y,dx,dy in remaining:
            l,t,r,z=max(x,a),max(y,b),min(x+dx,a+w),min(y+dy,b+h)
            if l>=r or t>=z: pieces.append([x,y,dx,dy]);continue
            if y<t:pieces.append([x,y,dx,t-y])
            if z<y+dy:pieces.append([x,z,dx,y+dy-z])
            if x<l:pieces.append([x,t,l-x,z-t])
            if r<x+dx:pieces.append([r,t,x+dx-r,z-t])
        remaining=pieces
        if not remaining:break
    return remaining


def verify_receipt(path, slide_sha=None, session_id=None):
    """Rebuild the exported image from the retained captures, never the WSI."""
    from PIL import Image
    path=Path(path);root=path.parent;receipt=json.loads(path.read_text())
    if slide_sha and receipt['slide_sha256']!=slide_sha:raise ValueError('Memory belongs to another slide')
    if session_id and receipt['session_id']!=session_id:raise ValueError('Memory belongs to another session')
    source_mpp=receipt['source_mpp'];mpp=receipt['output_mpp']
    if not positive(source_mpp) or not positive(mpp):raise ValueError('Invalid memory scale')
    x,y,w,h=receipt['bounds_level0'];sizes=receipt['output_size']
    if any(type(v)!=int for v in (x,y,w,h)) or min(x,y)<0 or min(w,h)<=0:raise ValueError('Invalid export bounds')
    if len(sizes)!=2 or any(type(v)!=int or v<=0 for v in sizes) or sizes[0]*sizes[1]>32_000_000:raise ValueError('Invalid memory export size')
    if any(not math.isclose(mpp[i],v*source_mpp[i]/sizes[i],rel_tol=1e-8) for i,v in enumerate((w,h))):raise ValueError('Memory output scale differs from geometry')
    rectangles=[];captures=receipt['captures'];ids=set()
    for cap in captures:
        if cap['id'] in ids:raise ValueError('Duplicate capture in receipt')
        ids.add(cap['id'])
        if cap['slide_sha256']!=receipt['slide_sha256'] or cap['session_id']!=receipt['session_id']:raise ValueError('Capture identity mismatch')
        if cap['source_mpp']!=source_mpp or not positive(cap['effective_mpp']):raise ValueError('Capture scale mismatch')
        if any(cap['effective_mpp'][i]>mpp[i]+1e-9 for i in (0,1)):raise ValueError('Capture resolution is insufficient')
        bounds=cap['bounds_level0'];a,b,cw,ch=bounds
        if any(type(v)!=int for v in bounds) or min(a,b)<0 or min(cw,ch)<=0:raise ValueError('Invalid capture geometry')
        if cap['objective'] not in (2.5,5,10,20,40,60) or cap['profile_id']!='virtual-camera-v1':raise ValueError('Unknown camera profile')
        if cw*source_mpp[0]>500*40/cap['objective']+source_mpp[0] or ch*source_mpp[1]>375*40/cap['objective']+source_mpp[1]:raise ValueError('Capture exceeds calibrated FOV')
        capture_file=safe(root,cap['image_file'])
        if sha(capture_file)!=cap['image_sha256']:raise ValueError('Captured pixels changed')
        with Image.open(capture_file) as im:
            if list(im.size)!=cap['output_size']:raise ValueError('Capture size mismatch')
            if any(not math.isclose(cap['effective_mpp'][i],v*source_mpp[i]/im.size[i],rel_tol=1e-8) for i,v in enumerate((cw,ch))):raise ValueError('Capture sampling mismatch')
        rectangles.append(bounds)
    if holes([x,y,w,h],rectangles):raise ValueError('Memory has uncaptured gaps')
    output=Image.new('RGB',sizes)
    for cap in sorted(captures,key=lambda c:(-max(c['effective_mpp']),c['id'])):
        a,b,cw,ch=cap['bounds_level0'];l,t,r,z=max(x,a),max(y,b),min(x+w,a+cw),min(y+h,b+ch)
        if l>=r or t>=z:continue
        dest=[round((l-x)*sizes[0]/w),round((t-y)*sizes[1]/h),round((r-x)*sizes[0]/w),round((z-y)*sizes[1]/h)]
        if dest[2]<=dest[0] or dest[3]<=dest[1]:continue
        with Image.open(safe(root,cap['image_file'])) as im:
            box=((l-a)*im.width/cw,(t-b)*im.height/ch,(r-a)*im.width/cw,(z-b)*im.height/ch)
            output.paste(im.resize((dest[2]-dest[0],dest[3]-dest[1]),Image.Resampling.LANCZOS,box=box),dest[:2])
    exported=safe(root,receipt['input_file'])
    if sha(exported)!=receipt['input_sha256']:raise ValueError('Memory input digest mismatch')
    with Image.open(exported) as im:
        if im.size!=output.size or im.convert('RGB').tobytes()!=output.tobytes():raise ValueError('Model input contains pixels not derived from captured memory')
    return receipt


def verify_bundle(path, slide_sha=None, session_id=None):
    """Verify a single ROI or a streaming tile bag with exact acquired coverage."""
    path=Path(path);value=json.loads(path.read_text())
    if value.get('kind') not in (None, 'tile_bag'):
        raise ValueError('Unknown Agent Memory input kind')
    if value.get('kind')!='tile_bag':return verify_receipt(path,slide_sha,session_id)
    if slide_sha and value['slide_sha256']!=slide_sha:raise ValueError('Bag belongs to another slide')
    if session_id and value['session_id']!=session_id:raise ValueError('Bag belongs to another session')
    if not positive(value['requested_mpp']):raise ValueError('Invalid bag scale')
    bounds=value['bounds_level0'];x,y,w,h=bounds
    if any(type(v)!=int for v in bounds) or min(x,y)<0 or min(w,h)<=0:raise ValueError('Invalid bag bounds')
    rectangles=[];files=set()
    if not value['tiles'] or len(value['tiles'])>100000:raise ValueError('Invalid bag tile count')
    for tile in value['tiles']:
        member=safe(path.parent,tile['receipt_file'])
        if member in files or sha(member)!=tile['receipt_sha256']:raise ValueError('Invalid or duplicate tile receipt')
        files.add(member)
        receipt=verify_receipt(member,value['slide_sha256'],value['session_id'])
        if receipt['source_mpp']!=value['source_mpp']:raise ValueError('Bag scale mismatch')
        a,b,c,d=receipt['bounds_level0']
        if a<x or b<y or a+c>x+w or b+d>y+h:raise ValueError('Tile outside bag scope')
        rectangles.append([a,b,c,d])
    if holes(bounds,rectangles):raise ValueError('Bag has uncaptured gaps')
    return value


def verify_memory(run,manifest,source,execution):
    errors=[]
    try:
        path=safe(run,manifest['artifacts'].get('memory_receipt'))
        if sha(path)!=source.get('memory_receipt_sha256'):raise ValueError('Source memory receipt digest mismatch')
        receipt=verify_bundle(path,source['slide_sha256'],source.get('memory_session_id'))
        if receipt['bounds_level0']!=source['bounds_level0']:raise ValueError('Memory export does not cover the requested source')
        if receipt.get('kind')=='tile_bag':
            coverage=json.loads(safe(run,manifest['artifacts']['coverage_record']).read_text())
            allowed={}
            from PIL import Image
            for tile in receipt['tiles']:
                member=json.loads(safe(path.parent,tile['receipt_file']).read_text())
                with Image.open(safe(path.parent,member['input_file'])) as im:
                    allowed[tuple(member['bounds_level0'])]=hashlib.sha256(im.convert('RGB').tobytes()).hexdigest()
            for tile in coverage['tiles']:
                if allowed.get(tuple(tile['bounds_level0']))!=tile.get('native_rgb_sha256'):
                    raise ValueError('Executed WSI tile is not a retained memory input')
            memory_mpp=receipt['requested_mpp']
        else:
            if receipt['input_sha256']!=source['native_roi_sha256']:raise ValueError('Source input is not the captured-memory export')
            memory_mpp=receipt['output_mpp']
        if execution.get('memory_receipt_sha256')!=sha(path):raise ValueError('Execution is not bound to captured memory')
        model_mpp=execution.get('preprocessing',{}).get('model_input_mpp')
        if not positive(model_mpp) or any(model_mpp[i]+1e-9<memory_mpp[i] for i in (0,1)):raise ValueError('Model requires finer pixels than the memory input provides')
        worker=json.loads(safe(run,manifest['artifacts'].get('memory_worker')).read_text())
        if worker.get('isolation')!='landlock+seccomp' or worker.get('completed') is not True or worker.get('memory_receipt_sha256')!=sha(path) or worker.get('network_access') is not False:
            raise ValueError('Execution requires a completed isolated memory worker')
        for context in source.get('context_records',[]):
            verify_receipt(safe(run,context['memory_receipt']),source['slide_sha256'],source['memory_session_id'])
    except (ValueError,KeyError,TypeError,OSError,ImportError) as exc:
        errors.append('Agent Memory verification failed: '+str(exc))
    return errors
