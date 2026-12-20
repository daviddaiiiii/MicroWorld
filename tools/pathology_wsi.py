"""Verify GPFM + MaxMIL whole-slide tile-bag results."""
import ast
import json
import math
import struct

from pathology_virtual import SHA, safe_file, sha256


def finite(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)


def feature_shape(path):
    """Read a bounded NumPy header without loading a pickle or importing NumPy."""
    with path.open('rb') as f:
        if f.read(6) != b'\x93NUMPY':raise ValueError('Invalid NPY signature')
        version = f.read(2)
        if version not in (b'\x01\x00',b'\x02\x00'):raise ValueError('Unsupported NPY version')
        n = struct.unpack('<H' if version[0]==1 else '<I',f.read(2 if version[0]==1 else 4))[0]
        if n > 65536:raise ValueError('Excessive feature header')
        header = ast.literal_eval(f.read(n).decode('latin1'))
        shape = header['shape']
        if header['descr'] not in ('<f2','<f4') or header['fortran_order'] is not False:
            raise ValueError('Expected row-major numeric features')
        if not isinstance(shape,tuple) or len(shape)!=2 or any(type(v)!=int or v<=0 for v in shape):
            raise ValueError('Invalid feature shape')
        width = 2 if header['descr']=='<f2' else 4
        if path.stat().st_size != f.tell()+shape[0]*shape[1]*width:
            raise ValueError('Truncated or oversized feature bag')
        # Check every scalar; a hash does not establish numerically usable features.
        for block in iter(lambda:f.read(65536),b''):
            if any(not math.isfinite(v[0]) for v in struct.iter_unpack('<e' if width==2 else '<f',block)):
                raise ValueError('Nonfinite features')
        return list(shape)


def verify_wsi(root, manifest, source, execution):
    if 'wsi_output_profile' in source or 'wsi_output_profile' in execution:
        return ['Unsupported named WSI output profile']
    errors=[]
    artifacts=manifest['artifacts']
    def record(name):
        path=safe_file(root,artifacts.get(name))
        if path is None:raise ValueError('Missing '+name)
        value=json.loads(path.read_text())
        if not isinstance(value,dict):raise ValueError('Invalid '+name)
        return value,path
    try:
        if manifest['routing'].get('analysis_scope')!='wsi' or manifest['routing'].get('task_scale') not in {'wsi','slide'}:
            errors.append('WSI tile-bag profile requires an explicit WSI route')
        features=safe_file(root,artifacts.get('scale_matched_input'))
        if features is None or sha256(features)!=source.get('model_input_sha256'):
            errors.append('WSI feature bag digest differs from source record')
        coverage,coverage_path=record('coverage_record')
        prediction,_=record('prediction')
        result,_=record('result')
        request,request_path=record('wsi_request')
        if execution.get('request_sha256')!=sha256(request_path):
            errors.append('WSI execution is not bound to the frozen request')
        for key in ('slide_sha256','prompt_id','checkpoint','checkpoint_sha256','encoder_sha256','fold','threshold'):
            if request.get(key) != execution.get(key):errors.append('WSI request/execution mismatch: '+key)
        for value in (coverage,prediction,result):
            for key in ('slide_sha256','model_input_sha256'):
                if value.get(key)!=source.get(key):errors.append('WSI output source binding mismatch: '+key)
        for key in ('model','checkpoint','checkpoint_sha256','training_domain','actual_output_labels','encoder_sha256'):
            if not result.get(key) or result.get(key)!=execution.get(key):errors.append('WSI result inference mismatch: '+key)
        for key in ('encoder_sha256','runner_sha256'):
            if not isinstance(execution.get(key),str) or not SHA.fullmatch(execution[key]):errors.append('WSI execution missing '+key)
        if execution.get('coverage_sha256')!=sha256(coverage_path):errors.append('WSI executed coverage digest mismatch')
        if execution.get('input_profile')!='wsi_tile_bag':errors.append('WSI execution has wrong input profile')
        if execution.get('patient_excluded_from_head_training_and_validation') is not True:
            errors.append('WSI head training/validation patient exclusion must be documented')
        tiles=coverage.get('tiles')
        if not isinstance(tiles,list) or not tiles:raise ValueError('WSI coverage requires actual executed tiles')
        count=len(tiles)
        if any(v!=count for v in (coverage.get('tile_count'),execution.get('tile_count'),result.get('tile_count'))):
            errors.append('WSI tile counts disagree')
        if features and feature_shape(features)!=coverage.get('feature_shape'):
            errors.append('WSI feature shape differs from coverage')
        if coverage.get('feature_shape') != [count,1024]:errors.append('GPFM WSI feature bag must have one 1024D row per tile')
        size=source.get('slide_dimensions')
        if coverage.get('slide_dimensions')!=size:errors.append('WSI coverage dimensions differ from source')
        seen=set()
        for i,tile in enumerate(tiles):
            if not isinstance(tile,dict):raise ValueError('Invalid WSI tile record')
            bounds=tile.get('bounds_level0')
            if tile.get('tile')!=i:errors.append('WSI tile indices must match feature row order')
            if not isinstance(bounds,list) or len(bounds)!=4 or any(type(v)!=int for v in bounds):
                raise ValueError('Invalid WSI tile geometry')
            x,y,w,h=bounds
            if x<0 or y<0 or min(w,h)<=0 or max(w,h)>512 or x+w>size[0] or y+h>size[1]:
                errors.append('WSI tile outside source or documented tile size')
            if tuple(bounds) in seen:errors.append('Duplicate WSI tile')
            seen.add(tuple(bounds))
            digest=tile.get('native_rgb_sha256')
            if not isinstance(digest,str) or not SHA.fullmatch(digest):errors.append('WSI tile lacks native pixel digest')
        for key in ('sampling_policy','exclusions','model_aggregation'):
            if not isinstance(coverage.get(key),str) or not coverage[key]:errors.append('WSI coverage missing '+key)
            if manifest.get('wsi_coverage',{}).get(key)!=coverage.get(key):errors.append('WSI declared/executed coverage mismatch: '+key)
        logits=prediction.get('tile_logits')
        if not isinstance(logits,list) or len(logits)!=count or any(not isinstance(v,list) or len(v)!=2 or not all(finite(x) for x in v) for v in logits):
            raise ValueError('WSI requires finite two-class logits for every tile')
        maxima=[max(row[c] for row in logits) for c in (0,1)]
        reported=prediction.get('slide_logits')
        if not isinstance(reported,list) or len(reported)!=2 or not all(finite(x) for x in reported) or any(abs(a-b)>1e-5 for a,b in zip(maxima,reported)):
            errors.append('MaxMIL slide logits must be per-class maxima of actual tile logits')
        offset=max(maxima); terms=[math.exp(x-offset) for x in maxima];score=terms[1]/sum(terms)
        if not finite(result.get('positive_score')) or abs(result['positive_score']-score)>1e-6:
            errors.append('WSI score differs from executed MaxMIL aggregation')
        threshold=result.get('threshold')
        if not finite(threshold) or not 0<=threshold<=1 or threshold!=execution.get('threshold'):
            raise ValueError('WSI threshold differs from frozen operating point')
        labels=execution.get('actual_output_labels')
        if labels!=['metastasis absent','metastasis present'] or prediction.get('class_order')!=labels:
            errors.append('WSI class order must match the trained binary metastasis head')
        elif result.get('prediction')!=labels[int(score>=threshold)]:errors.append('WSI predicted label differs from score and threshold')
    except (ValueError,TypeError,KeyError,OSError,AttributeError,struct.error,SyntaxError) as exc:
        errors.append('Invalid WSI evidence: '+str(exc))
    return errors
