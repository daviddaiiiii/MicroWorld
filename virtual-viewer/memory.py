"""Calibrated, persistent agent captures and resumable virtual stage scanning.

Only capture() reads the original slide. All other agent image operations use
immutable capture files. Coordinates remain in level-0 pixels throughout.
"""
import hashlib
import io
import math
import random
import threading
import time
import uuid
from pathlib import Path

from PIL import Image
from store import digest, now, read_json, write_json

PROFILE = {'id': 'virtual-camera-v1', 'reference_objective': 40,
           'reference_fov_um': [500., 375.], 'sensor_pixels': [2000, 1500],
           'objectives': [2.5, 5, 10, 20, 40, 60]}
MAX_PIXELS = 32_000_000


def positive_pair(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2 and
            all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in value))


def uncovered(target, rectangles):
    """Exact rectangle-union subtraction; duplicates/overlaps never hide holes."""
    remaining = [list(target)]
    for a, b, w, h in rectangles:
        next_remaining = []
        for x, y, dx, dy in remaining:
            l, t, r, bot = max(x, a), max(y, b), min(x+dx, a+w), min(y+dy, b+h)
            if l >= r or t >= bot:
                next_remaining.append([x, y, dx, dy]); continue
            if y < t: next_remaining.append([x, y, dx, t-y])
            if bot < y+dy: next_remaining.append([x, bot, dx, y+dy-bot])
            if x < l: next_remaining.append([x, t, l-x, bot-t])
            if r < x+dx: next_remaining.append([r, t, x+dx-r, bot-t])
        remaining = next_remaining
        if not remaining: break
    return remaining


class AgentMemory:
    def __init__(self, store):
        self.store = store
        self.root = store.root / 'memory'
        self.root.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.workers = {}
        self.mosaics = {}

    def base(self, sid):
        self.store.meta(sid)  # validates identifier and existence
        return self.root / sid

    def session(self, sid):
        with self.lock:
            base = self.base(sid)
            pointer = read_json(base / 'current.json')
            if not pointer:
                session_id = uuid.uuid4().hex
                meta = self.store.meta(sid)
                value = dict(id=session_id, slide_sha256=sid, profile=PROFILE, objective=40,
                             center=[meta['width']/2, meta['height']/2], created_at=now(),
                             mpp=meta['mpp'], scale_provenance='Recorded source metadata', captures=[],
                             revision=0, job=None)
                write_json(base / session_id / 'session.json', value)
                write_json(base / 'current.json', {'id': session_id})
            else:
                value = read_json(base / pointer['id'] / 'session.json')
            return value

    def folder(self, session):
        return self.root / session['slide_sha256'] / session['id']

    def save(self, session, event, **details):
        session['revision'] += 1
        session['updated_at'] = now()
        folder = self.folder(session)
        # A committed session is authoritative; events are a bounded UI timeline.
        write_json(folder / 'session.json', session)
        with (folder / 'events.jsonl').open('a') as stream:
            import json
            stream.write(json.dumps({'revision': session['revision'], 'at': session['updated_at'],
                                     'event': event, **details}) + '\n')

    def geometry(self, session, center=None):
        mpp = session['mpp']
        if not positive_pair(mpp):
            raise ValueError('Source MPP is missing. Record X/Y µm per pixel and its provenance before scanning.')
        meta = self.store.meta(session['slide_sha256'])
        factor = 40 / session['objective']
        physical = [v*factor for v in PROFILE['reference_fov_um']]
        w, h = [max(1, round(v/s)) for v, s in zip(physical, mpp)]
        w, h = min(w, meta['width']), min(h, meta['height'])
        cx, cy = center or session['center']
        x = min(max(0, round(cx-w/2)), meta['width']-w)
        y = min(max(0, round(cy-h/2)), meta['height']-h)
        # Never generate samples finer than the source. Edge fields are clipped.
        requested_mpp = [physical[i]/PROFILE['sensor_pixels'][i] for i in (0, 1)]
        output = [max(1, math.floor(size*mpp[i]/max(mpp[i], requested_mpp[i])))
                  for i, size in enumerate((w, h))]
        effective = [size*mpp[i]/output[i] for i, size in enumerate((w, h))]
        return dict(bounds_level0=[x, y, w, h], output_size=output,
                    effective_mpp=effective, requested_mpp=requested_mpp,
                    fov_um=[w*mpp[0], h*mpp[1]],
                    source_limited=any(mpp[i] > requested_mpp[i] for i in (0, 1)))

    def status(self, sid):
        with self.lock:
            session = self.session(sid)
            job = session.get('job')
            if job and job['state'] in ('running', 'queued') and sid not in self.workers:
                job['state'] = 'paused'
                job['message'] = 'Service restarted; resume from the last committed capture.'
                self.save(session, 'interrupted')
            result = dict(session)
            if job:
                result['job'] = {key:value for key,value in job.items() if key!='positions'}
            result['capture_count'] = len(session['captures'])
            result['captures'] = session['captures'][-100:]
            result['calibrated'] = positive_pair(session['mpp'])
            if result['calibrated']:
                result.update(self.geometry(session))
                result['current_capture']=next((c for c in reversed(session['captures'])
                    if c['bounds_level0']==result['bounds_level0'] and c['output_size']==result['output_size']),None)
            if job:
                target = job['target']
                missing = uncovered(target, [c['bounds_level0'] for c in session['captures']
                                            if all(c['effective_mpp'][i] <= job['required_mpp'][i]+1e-9 for i in (0, 1))])
                result['coverage_fraction'] = 1-sum(r[2]*r[3] for r in missing)/(target[2]*target[3])
            return result

    def configure(self, sid, objective=None, mpp=None, provenance=None):
        with self.lock:
            session = self.session(sid)
            if session.get('job') and session['job']['state'] in ('planned', 'running', 'queued', 'paused', 'failed'):
                raise ValueError('Cancel or finish the current scan before changing its camera profile.')
            if objective is not None:
                if (isinstance(objective, bool) or
                        not isinstance(objective, (int, float)) or
                        not math.isfinite(objective) or
                        objective not in PROFILE['objectives']):
                    raise ValueError('Objective must be one of 2.5, 5, 10, 20, 40 or 60')
                session['objective'] = objective
            if mpp is not None:
                if not positive_pair(mpp) or not isinstance(provenance, str) or not provenance.strip():
                    raise ValueError('Positive X/Y MPP and explicit provenance are required')
                if session['captures']: raise ValueError('Calibration is immutable after the first capture.')
                recorded = self.store.meta(sid)['mpp']
                if positive_pair(recorded) and list(mpp) != recorded:
                    raise ValueError('Cannot override recorded source MPP')
                session.update(mpp=list(mpp), scale_provenance=provenance.strip())
            self.save(session, 'configured')
            return self.status(sid)

    def clear(self, sid):
        """Start a fresh capture-only session without altering the slide or user ROI.

        Prior capture files remain retained for already-exported evidence bundles,
        but are no longer reachable through the active Agent Memory session.
        """
        with self.lock:
            previous = self.session(sid)
            previous_id = previous['id']
            capture_count = len(previous['captures'])
            job = previous.get('job')
            if job and job.get('state') not in ('completed', 'cancelled'):
                job.update(state='cancelled', message='Cancelled when Agent Memory was cleared.')
                self.save(previous, 'cancelled_for_memory_clear')

            fresh = dict(id=uuid.uuid4().hex, slide_sha256=sid, profile=PROFILE,
                         objective=previous['objective'], center=list(previous['center']),
                         created_at=now(), mpp=list(previous['mpp']),
                         scale_provenance=previous['scale_provenance'], captures=[],
                         revision=0, job=None)
            folder = self.folder(fresh)
            folder.mkdir(parents=True, exist_ok=False)
            write_json(folder / 'session.json', fresh)
            write_json(self.base(sid) / 'current.json', {'id': fresh['id']})
            self.store.viewport(sid, 'agent', self.geometry(fresh)['bounds_level0'])
            self.save(fresh, 'memory_cleared', previous_session_id=previous_id,
                      cleared_capture_count=capture_count)
            self.mosaics = {key: value for key, value in self.mosaics.items() if key[0] != sid}
            return {**self.status(sid), 'cleared_session_id': previous_id,
                    'cleared_capture_count': capture_count}

    def move(self, sid, center=None, seed=None):
        with self.lock:
            session = self.session(sid)
            if session.get('job') and session['job']['state'] in ('running', 'queued'):
                raise ValueError('Pause the running scan before moving the stage.')
            meta = self.store.meta(sid)
            if seed is not None:
                if type(seed) is not int: raise ValueError('Random seed must be an integer')
                rng = random.Random(seed)
                center = [rng.uniform(0, meta['width']), rng.uniform(0, meta['height'])]
                session['random_seed'] = seed
            if not isinstance(center, list) or len(center) != 2 or any(type(v) not in (int,float) or not math.isfinite(v) for v in center):
                raise ValueError('Stage center must contain two finite coordinates')
            if not (0 <= center[0] <= meta['width'] and 0 <= center[1] <= meta['height']):
                raise ValueError('Stage center is outside slide')
            session['center'] = center
            bounds = self.geometry(session)['bounds_level0']
            self.store.viewport(sid, 'agent', bounds)
            self.save(session, 'moved', bounds_level0=bounds)
            return self.status(sid)

    def capture(self, sid, *, scan=False):
        with self.lock:
            session = self.session(sid)
            if not scan and session.get('job') and session['job']['state'] in ('running','queued'):
                raise ValueError('Scan owns the camera until paused or completed')
            geometry = self.geometry(session)
            for old in session['captures']:
                if old['bounds_level0'] == geometry['bounds_level0'] and old['output_size'] == geometry['output_size']:
                    self.verify_capture(session, old)
                    self.save(session, 'capture_reused', capture_id=old['id'])
                    return old
            x, y, w, h = geometry['bounds_level0']
            with self.store.lock:
                source, _ = self.store.handle(sid)
                downsample = min(w/geometry['output_size'][0], h/geometry['output_size'][1])
                level = source.get_best_level_for_downsample(downsample)
                down = source.level_downsamples[level]
                size = [math.ceil(w/down), math.ceil(h/down)]
                if size[0]*size[1] > MAX_PIXELS:
                    raise ValueError('Field exceeds safe decoder size at recorded MPP')
                rgba = source.read_region((x, y), level, size)
                image = Image.new('RGB', rgba.size, 'white'); image.paste(rgba, mask=rgba.getchannel('A'))
                image = self.store.srgb(image, source).resize(geometry['output_size'], Image.Resampling.LANCZOS,
                                                             box=(0, 0, w/down, h/down))
            cid = uuid.uuid4().hex
            folder = self.folder(session) / 'captures'; folder.mkdir(exist_ok=True)
            path = folder / (cid+'.png')
            # Keep captures lossless without making stage motion wait on the
            # much slower default PNG compression for every full sensor frame.
            image.save(path, compress_level=1)
            record = dict(id=cid, session_id=session['id'], slide_sha256=sid,
                          captured_at=now(), objective=session['objective'], profile_id=PROFILE['id'],
                          source_mpp=session['mpp'], scale_provenance=session['scale_provenance'],
                          source_level=level, image_sha256=digest(path), **geometry)
            write_json(folder / (cid+'.json'), record)
            session['captures'].append(record)
            self.store.viewport(sid, 'agent', geometry['bounds_level0'])
            self.save(session, 'captured', capture_id=cid, bounds_level0=record['bounds_level0'])
            return record

    def verify_capture(self, session, record):
        path = self.folder(session) / 'captures' / (record['id']+'.png')
        if digest(path) != record['image_sha256']: raise ValueError('Captured image checksum mismatch')
        with Image.open(path) as im:
            if list(im.size) != record['output_size']: raise ValueError('Captured dimensions mismatch')
        return path

    def capture_file(self, sid, cid):
        session = self.session(sid)
        for record in session['captures']:
            if record['id'] == cid: return self.verify_capture(session, record)
        raise FileNotFoundError('Capture does not belong to this slide memory')

    def select(self, sid, bounds, output_mpp):
        session = self.session(sid); bounds = self.store.bounds(sid, bounds)
        if not positive_pair(output_mpp): raise ValueError('Requested output MPP must be positive')
        x, y, w, h = bounds
        records = [c for c in session['captures']
                   if all(c['effective_mpp'][i] <= output_mpp[i]+1e-9 for i in (0,1))
                   and c['bounds_level0'][0] < x+w and c['bounds_level0'][1] < y+h
                   and c['bounds_level0'][0]+c['bounds_level0'][2] > x
                   and c['bounds_level0'][1]+c['bounds_level0'][3] > y]
        if uncovered(bounds, [c['bounds_level0'] for c in records]):
            raise PermissionError('Requested region is not fully captured at the required resolution. Scan it into Agent Memory first.')
        return session, bounds, records

    def compose(self, sid, bounds, output_mpp):
        session, (x,y,w,h), records = self.select(sid, bounds, output_mpp)
        sizes = [max(1, math.floor(v*session['mpp'][i]/output_mpp[i])) for i,v in enumerate((w,h))]
        if sizes[0]*sizes[1] > MAX_PIXELS: raise ValueError('Memory export too large; use smaller model tiles')
        output = Image.new('RGB', sizes)
        # Paste coarse captures first; finer captures deterministically replace them.
        for record in sorted(records, key=lambda c: (-max(c['effective_mpp']), c['id'])):
            a,b,cw,ch = record['bounds_level0']; l,t,r,bot=max(x,a),max(y,b),min(x+w,a+cw),min(y+h,b+ch)
            dest=[round((l-x)*sizes[0]/w), round((t-y)*sizes[1]/h),round((r-x)*sizes[0]/w),round((bot-y)*sizes[1]/h)]
            if dest[2]<=dest[0] or dest[3]<=dest[1]: continue
            with Image.open(self.verify_capture(session, record)) as im:
                box=((l-a)*im.width/cw,(t-b)*im.height/ch,(r-a)*im.width/cw,(bot-b)*im.height/ch)
                crop=im.resize((dest[2]-dest[0],dest[3]-dest[1]),Image.Resampling.LANCZOS,box=box)
                output.paste(crop, dest[:2])
        receipt=dict(schema_version=1, session_id=session['id'], slide_sha256=sid, bounds_level0=[x,y,w,h],
                     artifact_role='acquisition_input',pathology_result_allowed=False,
                     output_size=sizes, output_mpp=[w*session['mpp'][0]/sizes[0], h*session['mpp'][1]/sizes[1]],
                     captures=records, source_mpp=session['mpp'], profile=PROFILE,
                     composition='coarse-to-fine LANCZOS crops; deterministic capture-id tie-break; no uncaptured pixels')
        return output, receipt

    def preview(self, sid, bounds, max_size=1600):
        """Choose the finest fully acquired display scale without upsampling."""
        if type(max_size) is not int or not 64<=max_size<=2048:raise ValueError('Invalid preview size')
        session=self.session(sid);bounds=self.store.bounds(sid,bounds)
        if not positive_pair(session['mpp']):raise ValueError('Record source MPP before capture')
        minimum=max(1,bounds[2]/max_size,bounds[3]/max_size)
        factors=sorted({max(minimum,*(c['effective_mpp'][i]/session['mpp'][i] for i in (0,1))) for c in session['captures']})
        for factor in factors:
            try:return self.compose(sid,bounds,[v*factor for v in session['mpp']])
            except PermissionError:continue
        raise PermissionError('Requested region contains unscanned pixels. Capture it into Agent Memory first.')

    def export(self, sid, bounds, output_mpp, destination):
        """Retain a self-contained input, source captures and derivation receipt."""
        destination=Path(destination)
        if destination.exists(): raise ValueError('Memory export destination already exists')
        image,receipt=self.compose(sid,bounds,output_mpp)
        destination.mkdir(parents=True)
        image.save(destination/'input.png')
        session=self.session(sid)
        import shutil
        for record in receipt['captures']:
            filename=record['id']+'.png'
            shutil.copyfile(self.verify_capture(session,record),destination/filename)
            record['image_file']=filename
        receipt.update(input_file='input.png',input_sha256=digest(destination/'input.png'),exported_at=now(),
                       artifact_role='acquisition_input',pathology_result_allowed=False)
        write_json(destination/'receipt.json',receipt)
        return receipt

    @staticmethod
    def mosaic_area(records):
        """The connected captured area containing the newest field, by geometry.

        Spatial buckets keep distant scout fields from shrinking the local
        preview, without consulting any uncaptured image pixels.
        """
        if not records: return []
        cell=max(max(c['bounds_level0'][2:]) for c in records)
        buckets={}; cells=[]
        for index, record in enumerate(records):
            x,y,w,h=record['bounds_level0']
            keys=[(a,b) for a in range(x//cell,(x+w)//cell+1)
                  for b in range(y//cell,(y+h)//cell+1)]
            cells.append(keys)
            for key in keys: buckets.setdefault(key,set()).add(index)
        selected={len(records)-1}; pending=[len(records)-1]
        while pending:
            index=pending.pop();x,y,w,h=records[index]['bounds_level0']
            candidates=set().union(*(buckets[key] for key in cells[index]))-selected
            for other in candidates:
                a,b,dw,dh=records[other]['bounds_level0']
                if a<=x+w and x<=a+dw and b<=y+h and y<=b+dh:
                    selected.add(other);pending.append(other)
        return [record for index,record in enumerate(records) if index in selected]

    def mosaic(self, sid, size=800, fit='slide'):
        if fit not in ('slide','area','all'): raise ValueError('Unknown memory view')
        # session() returns a private snapshot. Rendering immutable captures
        # can take minutes and must leave the camera and status lock available.
        session=self.session(sid); meta=self.store.meta(sid)
        records=session['captures']
        if fit=='area': records=self.mosaic_area(records)
        bounds=[0,0,meta['width'],meta['height']]
        if fit!='slide' and records:
            left=min(c['bounds_level0'][0] for c in records)
            top=min(c['bounds_level0'][1] for c in records)
            right=max(c['bounds_level0'][0]+c['bounds_level0'][2] for c in records)
            bottom=max(c['bounds_level0'][1]+c['bounds_level0'][3] for c in records)
            bounds=[left,top,right-left,bottom-top]
        left,top,width,height=bounds
        scale=size/max(width,height);key=(sid,session['id'],size,fit,tuple(bounds))
        ids=[c['id'] for c in records]
        with self.lock:
            cached=self.mosaics.get(key)
        if cached and ids[:len(cached[0])]==cached[0]:
            previous,canvas=cached;count=len(previous)
            canvas=canvas.copy()
        else:
            count=0
            canvas=Image.new('RGB',(max(1,round(width*scale)),max(1,round(height*scale))),'#e6e8e4')
        for record in records[count:]:
            x,y,w,h=record['bounds_level0']
            x0,y0=round((x-left)*scale),round((y-top)*scale)
            x1,y1=round((x+w-left)*scale),round((y+h-top)*scale)
            with Image.open(self.verify_capture(session,record)) as im:
                canvas.paste(im.resize((max(1,x1-x0),max(1,y1-y0)),Image.Resampling.LANCZOS),(x0,y0))
        with self.lock:
            if len(self.mosaics)>4:self.mosaics.clear()
            self.mosaics[key]=(ids,canvas)
        result=canvas.copy()
        result.info['memory_view']={'fit':fit,'bounds_level0':bounds,'capture_count':len(records)}
        return result

    def export_bag(self, sid, bounds, output_mpp, destination, tile_size=512):
        """Export a bounded tile grid without ever decoding the original WSI.

        Captures are copied once; each model tile has its own derivation receipt.
        A bag records acquired coverage, not which tiles a model later executed.
        """
        import shutil
        session, bounds, records = self.select(sid, bounds, output_mpp)
        if type(tile_size) is not int or not 32 <= tile_size <= 4096:
            raise ValueError('Tile size must be 32–4096 pixels')
        destination = Path(destination)
        if destination.exists(): raise ValueError('Memory export destination already exists')
        x,y,w,h = bounds
        tw,th = [max(1,math.floor(tile_size*output_mpp[i]/session['mpp'][i])) for i in (0,1)]
        if math.ceil(w/tw)*math.ceil(h/th)>100000:
            raise ValueError('Export exceeds 100,000 tiles; split into regions')
        destination.mkdir(parents=True)
        for record in records:
            shutil.copyfile(self.verify_capture(session,record),destination/(record['id']+'.png'))
        tiles=[]
        for b in range(y,y+h,th):
            for a in range(x,x+w,tw):
                image,receipt=self.compose(sid,[a,b,min(tw,x+w-a),min(th,y+h-b)],output_mpp)
                stem='tile-'+str(len(tiles)).zfill(6)
                image.save(destination/(stem+'.png'))
                for capture in receipt['captures']:
                    capture['image_file']=capture['id']+'.png'
                    # A concurrent scan may have committed a finer capture since
                    # this export began. Include every actual derivation member.
                    if not (destination/capture['image_file']).exists():
                        shutil.copyfile(self.verify_capture(session,capture),destination/capture['image_file'])
                receipt.update(input_file=stem+'.png',input_sha256=digest(destination/(stem+'.png')),exported_at=now())
                write_json(destination/(stem+'.json'),receipt)
                tiles.append({'receipt_file':stem+'.json','receipt_sha256':digest(destination/(stem+'.json'))})
        bag=dict(schema_version=1,kind='tile_bag',session_id=session['id'],slide_sha256=sid,
                 artifact_role='acquisition_input',pathology_result_allowed=False,
                 bounds_level0=bounds,source_mpp=session['mpp'],requested_mpp=list(output_mpp),
                 tile_size=tile_size,tiles=tiles,exported_at=now(),acquisition_plan=session.get('job'))
        write_json(destination/'receipt.json',bag)
        return bag

    def plan(self, sid, task, bounds=None, margin_um=0, overlap=.1, interval=.3, required_mpp=None, reason=''):
        with self.lock:
            session=self.session(sid); meta=self.store.meta(sid)
            if session.get('job') and session['job']['state'] in ('running','queued','paused'):
                raise ValueError('Finish or cancel the existing scan first')
            if task not in ('nuclear','cell','structure','tissue','wsi'): raise ValueError('Unknown task scale')
            if not isinstance(reason,str) or not reason.strip(): raise ValueError('Record the acquisition purpose and scope')
            if type(margin_um) not in (int,float) or not math.isfinite(margin_um) or margin_um<0: raise ValueError('Invalid context margin')
            if type(overlap) not in (int,float) or not 0<=overlap<=.5: raise ValueError('Overlap must be 0–0.5')
            if type(interval) not in (int,float) or not .1<=interval<=10: raise ValueError('Capture interval must be 0.1–10 seconds')
            geometry=self.geometry(session)
            if task=='wsi': bounds=[0,0,meta['width'],meta['height']]
            elif bounds is None:
                selected=self.store.latest()
                if selected.get('slide_id')!=sid or selected.get('selection_cleared'): raise ValueError('Choose a target ROI for this task')
                bounds=selected['bounds_level0']
            x,y,w,h=self.store.bounds(sid,bounds)
            mx,my=[math.ceil(margin_um/s) for s in session['mpp']]
            x2,y2=min(meta['width'],x+w+mx),min(meta['height'],y+h+my)
            x,y=max(0,x-mx),max(0,y-my); target=[x,y,x2-x,y2-y]
            required_mpp=required_mpp or geometry['effective_mpp']
            if not positive_pair(required_mpp): raise ValueError('Invalid required MPP')
            if any(geometry['effective_mpp'][i]>required_mpp[i]+1e-9 for i in (0,1)):
                raise ValueError('Selected objective/source cannot supply the required model resolution')
            fw,fh=geometry['bounds_level0'][2:]
            def positions(start,end,field,limit):
                first=min(start,limit-field); last=min(max(first,end-field),limit-field)
                step=max(1,math.floor(field*(1-overlap)))
                values=list(range(first,last+1,step))
                if values[-1]!=last: values.append(last)
                return values
            xs,ys=positions(x,x2,fw,meta['width']),positions(y,y2,fh,meta['height'])
            if len(xs)*len(ys)>100000: raise ValueError('Plan exceeds 100,000 fields; split into regions')
            positions_list=[[a+fw/2,b+fh/2] for j,b in enumerate(ys) for a in (xs if j%2==0 else reversed(xs))]
            session['job']=dict(id=uuid.uuid4().hex,state='planned',task=task,target=target,
                                positions=positions_list,next_index=0,total=len(positions_list),interval=interval,
                                overlap=overlap,required_mpp=list(required_mpp),reason=reason,created_at=now(),
                                estimated_min_seconds=len(positions_list)*interval,
                                estimated_uncompressed_bytes=len(positions_list)*math.prod(geometry['output_size'])*3)
            self.save(session,'planned'); return self.status(sid)

    def control(self,sid,action):
        with self.lock:
            session=self.session(sid); job=session.get('job')
            if not job: raise ValueError('Plan a scan first')
            if action in ('pause','cancel'):
                if job['state'] not in ('completed','cancelled'):
                    job['state']='paused' if action=='pause' else 'cancelled';self.save(session,action)
            elif action in ('start','resume'):
                if job['state'] not in ('planned','paused','failed'): raise ValueError('Scan cannot be started from this state')
                if sid in self.workers: raise ValueError('Previous scan worker is finishing; retry shortly')
                job['state']='queued';self.save(session,'queued')
                thread=threading.Thread(target=self._scan,args=(sid,job['id']),daemon=True)
                self.workers[sid]=thread;thread.start()
            else: raise ValueError('Unknown scan action')
            return self.status(sid)

    def _scan(self,sid,jid):
        try:
            while True:
                with self.lock:
                    session=self.session(sid);job=session['job']
                    if job['id']!=jid or job['state'] not in ('queued','running'): return
                    if job['next_index']>=job['total']:
                        job['state']='completed';self.save(session,'completed');return
                    session['center']=job['positions'][job['next_index']];job['state']='running'
                    self.store.viewport(sid,'agent',self.geometry(session)['bounds_level0'])
                    self.save(session,'scan_moved')
                # A visible dwell occurs before acquisition; pause/cancel is checked again.
                time.sleep(job['interval'])
                with self.lock:
                    session=self.session(sid)
                    if session['job']['state']!='running' or session['job']['id']!=jid: return
                    self.capture(sid,scan=True)
                    session=self.session(sid);session['job']['next_index']+=1
                    self.save(session,'scan_progress')
        except Exception as exc:
            with self.lock:
                session=self.session(sid)
                if session.get('job',{}).get('id')==jid:
                    session['job'].update(state='failed',message=str(exc));self.save(session,'failed')
        finally:
            with self.lock:self.workers.pop(sid,None)
