"""Expose verified results and advisory improvement status."""
import contextlib
import io
import re
import sys
from functools import lru_cache
import threading
import hashlib
import time
VERIFY_LOCK = threading.RLock()
from pathlib import Path

from slide_records import read_json

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pathology_harness'/'scripts'))
from pathology_intake import verify_run
from pathology_method_gate import improvement_summary, receipt, require_task_intake
from pathology_region_proposal import FULL_RECORD, MASK_OVERLAY, PLAIN_RECORD
from pathology_virtual import safe_file


def verification(run, fresh=False):
    try:
        with VERIFY_LOCK:
            if fresh:
                return _check(run), None
            # Shared filesystems may coarsen timestamps. Hash small control files
            # as well; bound status caching to 60s even for unchanged large files.
            signature=[]
            for p in sorted(run.rglob('*')):
                if not p.is_file(): continue
                stat=p.stat()
                content=hashlib.sha256(p.read_bytes()).hexdigest() if stat.st_size <= 1024**2 else None
                signature.append((str(p.relative_to(run)),stat.st_ino,stat.st_size,
                                  stat.st_mtime_ns,stat.st_ctime_ns,content))
            return _verified(str(run.resolve()), tuple(signature), int(time.monotonic()//60))
    except OSError:
        return False, None


def verified(run, fresh=False):
    return verification(run, fresh)[0]


@lru_cache(maxsize=32)
def _verified(run_path, signature, interval):
    run=Path(run_path)
    passed=_check(run)
    return passed, improvement_summary(run) if passed else None


def _check(run):
    try:
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            return verify_run(run)==0
    except (ValueError,TypeError,KeyError,OSError):
        return False


def cases(store,sid,*,active_memory_only=False):
    store.meta(sid)
    latest=store.latest()
    pid=latest.get('id') if latest.get('slide_id')==sid and not latest.get('selection_cleared') else None
    active_session=read_json(store.root/'memory'/sid/'current.json',{}).get('id')
    records=[]
    for path in (store.root/'runs').glob('*/case_status.json'):
        if path.is_symlink() or not path.resolve().is_relative_to((store.root/'runs').resolve()):continue
        try:record=read_json(path)
        except (ValueError,OSError):continue
        if not isinstance(record,dict) or record.get('slide_id')!=sid or record.get('run_id')!=path.parent.name:continue
        public={k:record.get(k) for k in ('run_id','case_state','slide_id','prompt_id','task_scale','analysis_scope','model_status','next_action','updated_at')}
        public['matches_current_selection']=pid is not None and record.get('prompt_id')==pid
        public['matches_current_agent_region']=False
        matches_memory=False
        if active_session:
            try:
                source=read_json(path.parent/'source_record.json',{})
                matches_memory=source.get('memory_session_id')==active_session and source.get('slide_id')==sid
                if matches_memory and pid is None:
                    prompt=store.prompt(record['prompt_id'])
                    public['matches_current_agent_region']=(prompt.get('slide_id')==sid and
                        prompt.get('actor')=='agent' and prompt.get('selection_cleared') is False)
            except (ValueError, OSError, KeyError, TypeError):
                pass
        if active_memory_only and not matches_memory:
            continue
        # Historical runs still have metadata, but hashing their model weights
        # during every current-selection refresh blocks interactive results.
        relevant=public['matches_current_selection'] or public['matches_current_agent_region'] or active_memory_only
        public['result_verified']=False
        public['verification_deferred']=not relevant and record.get('result_verified') is True
        if relevant and record.get('result_verified') is not False:
            public['result_verified'], improvement=verification(path.parent)
            if public['result_verified']:
                public['improvement']=improvement
                prefix='/api/slides/'+sid+'/analysis/'+record['run_id']
                public.update(overlay_url=prefix+'/overlay',result_url=prefix+'/result')
                if (read_json(path.parent/'pathology_manifest.json').get('artifacts') or {}).get('report'):
                    public['report_url']=prefix+'/report'
        records.append(public)
    records.sort(key=lambda r:r.get('updated_at') or '',reverse=True)
    return {'current_prompt_id':pid,'cases':records}


def result_file(store,sid,rid,kind):
    store.meta(sid)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',rid) or kind not in {'overlay','report','result'}:
        raise ValueError('Unknown result')
    run=store.root/'runs'/rid
    if not run.resolve().is_relative_to((store.root/'runs').resolve()):raise ValueError('Invalid result path')
    status=read_json(run/'case_status.json',{})
    if status.get('slide_id')!=sid or not verified(run, fresh=True):
        raise ValueError('Result provenance could not be verified')
    if kind == 'overlay':
        plan = read_json(run/'method_plan.frozen.json', {}).get('plan', {})
        raster = plan.get('region_proposal')
        if isinstance(raster, dict) and raster.get('visualization') == MASK_OVERLAY:
            routed = require_task_intake(plan, run, legacy="harness_revision" not in plan)
            if routed['region_proposal_required']:
                record = FULL_RECORD if routed['region_proposal_full_review_required'] else PLAIN_RECORD
                return receipt(run, read_json(run/record)['overlay'])
    manifest=read_json(run/'pathology_manifest.json')
    path=safe_file(run,manifest.get('artifacts',{}).get(kind))
    if path is None:raise FileNotFoundError('Result artifact missing')
    return path
