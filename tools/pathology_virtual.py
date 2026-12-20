"""Additional evidence checks for virtual sources; physical QC is unchanged."""
import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timezone
from pathology_setup import validate_virtual_metadata

SHA = re.compile(r'^[a-f0-9]{64}$')
MEMORY_REQUIRED_FROM = datetime(2026,11,12,11,58,36,tzinfo=timezone.utc)


def sha256(path):
    path = Path(path).resolve()
    stat = path.stat()
    identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return _stable_digest(str(path), identity)


@lru_cache(maxsize=128)
def _stable_digest(path, identity):
    """Avoid rehashing immutable WSIs on every UI poll; invalidate on file changes."""
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b''):
            h.update(block)
    stat = Path(path).stat()
    if (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != identity:
        raise ValueError('Source changed during digest verification')
    return h.hexdigest()


def safe_file(root, value):
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        return None
    target = (root / value).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return None
    return target


def validate_route(route):
    errors = []
    if not isinstance(route, dict):
        return ['routing must be an object']
    if route.get('decision') not in {'direct_transfer', 'validated_adaptation', 'available_model'}:
        errors.append('routing.decision must identify an executable model route')
    for key in ('task_scale', 'training_domain', 'compatibility_rationale', 'limitations'):
        if not isinstance(route.get(key), str) or not route[key].strip():
            errors.append('routing.' + key + ' must be documented')
    if route.get('analysis_scope') not in {'roi', 'wsi'}:
        errors.append('routing.analysis_scope must be roi or wsi')
    if route.get('task_scale') in {'slide', 'wsi'} and route.get('analysis_scope') != 'wsi':
        errors.append('WSI task requires WSI analysis scope')
    labels = route.get('target_labels')
    output = route.get('actual_output_labels')
    if not isinstance(labels, list) or not labels or not all(isinstance(x, str) and x for x in labels):
        errors.append('routing.target_labels must be explicit')
    if not isinstance(output, list) or not output or not all(isinstance(x, str) and x for x in output):
        errors.append('routing.actual_output_labels must be explicit')
    return errors


def validate_source(record):
    errors = []
    if not isinstance(record, dict):
        return ['source_record must be an object']
    wsi = record.get('input_profile') == 'wsi_tile_bag'
    if 'wsi_output_profile' in record:
        errors.append('Unsupported named WSI output profile')
    if record.get('input_profile', 'native_roi') not in {'native_roi', 'wsi_tile_bag'}:
        errors.append('Unknown virtual input_profile')
    for key in ('slide_sha256', 'model_input_sha256' if wsi else 'native_roi_sha256', 'prompt_image_sha256'):
        if not isinstance(record.get(key), str) or not SHA.fullmatch(record[key]):
            errors.append('source_record.' + key + ' must be a SHA-256 digest')
    for key in ('prompt_id', 'slide_id', 'retained_source_uri', 'scale_provenance', 'color_policy'):
        if not isinstance(record.get(key), str) or not record[key]:
            errors.append('source_record.' + key + ' must be documented')
    if record.get('source_kind') != 'virtual_slide' or record.get('slide_id') != record.get('slide_sha256'):
        errors.append('source_record must identify the immutable virtual slide')
    if record.get('source_integrity_verified') is not True:
        errors.append('source_record.source_integrity_verified must be true')
    if record.get('pyramid_readable') is not True:
        errors.append('source_record.pyramid_readable must be true')
    mpp = record.get('native_mpp')
    if not isinstance(mpp, list) or len(mpp) != 2 or any(isinstance(v, bool) or not isinstance(v, (int,float)) or not math.isfinite(v) or v <= 0 for v in mpp):
        errors.append('source_record.native_mpp must contain two verified positive scales')
    bounds = record.get('bounds_level0')
    size = record.get('slide_dimensions')
    valid_bounds = isinstance(bounds, list) and len(bounds) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in bounds)
    valid_size = isinstance(size, list) and len(size) == 2 and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)
    if not valid_bounds or not valid_size:
        errors.append('source_record requires integer bounds and slide dimensions')
    elif bounds[0] < 0 or bounds[1] < 0 or min(bounds[2:]) <= 0 or bounds[0]+bounds[2] > size[0] or bounds[1]+bounds[3] > size[1]:
        errors.append('source_record ROI lies outside the slide')
    if wsi and valid_size and bounds != [0, 0, *size]:
        errors.append('WSI source bounds must identify the entire retained slide')
    return errors


def validate_execution(result,source):
    if not isinstance(result,dict):return ['Execution record must be an object']
    errors=[]
    if result.get('completed') is not True:errors.append('Execution must be complete')
    prep=result.get('preprocessing')
    if not isinstance(prep,dict):return errors+['Execution preprocessing must be documented']
    if prep.get('native_mpp')!=source.get('native_mpp'):
        errors.append('Execution native scale does not match source')
    mpp=prep.get('model_input_mpp')
    if not isinstance(mpp,list) or len(mpp)!=2 or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<=0 for v in mpp):
        errors.append('Execution model_input_mpp must contain two positive scales')
    if not isinstance(prep.get('method'),str) or not prep['method'].strip():
        errors.append('Execution preprocessing method must document resizing, normalization, tiling and padding')
    if prep.get('analyzed_bounds_level0')!=source.get('bounds_level0'):
        errors.append('Execution must cover the retained ROI; retain a new source for a cropped analysis')
    return errors


def verify_virtual(run_dir, manifest, errors):
    artifacts = manifest.get('artifacts', {})
    if not isinstance(artifacts, dict):
        return
    path = safe_file(run_dir, artifacts.get('source_record'))
    if path is None:
        errors.append('Virtual source_record artifact is required inside the run directory')
        return
    try:
        source = json.loads(path.read_text())
    except (ValueError, OSError):
        errors.append('Invalid virtual source_record JSON')
        return
    source_errors = validate_source(source)
    errors.extend(source_errors)
    if not isinstance(source, dict):
        return
    route = manifest.get('routing', {})
    route = route if isinstance(route,dict) else {}
    errors.extend(validate_route(route))
    errors.extend(validate_virtual_metadata(manifest.get('specimen_metadata')))
    wsi = source.get('input_profile') == 'wsi_tile_bag'
    native = safe_file(run_dir, artifacts.get('source_asset'))
    input_digest = ('memory_receipt_sha256' if manifest.get('schema_version',0)>=6 else 'slide_sha256') if wsi else 'native_roi_sha256'
    if native and sha256(native) != source.get(input_digest):
        errors.append('Retained WSI digest does not match source_record' if wsi else 'Native ROI digest does not match source_record')
    prompt_image = safe_file(run_dir, artifacts.get('prompt_image'))
    if prompt_image is None or sha256(prompt_image) != source.get('prompt_image_sha256'):
        errors.append('Retained prompt image digest does not match source_record')
    prompt_file = safe_file(run_dir, artifacts.get('prompt'))
    try:
        prompt = json.loads(prompt_file.read_text()) if prompt_file else {}
        if any(prompt.get(k) != source.get(v) for k,v in
               [('id','prompt_id'),('slide_id','slide_id'),('bounds_level0','bounds_level0'),
                ('image_sha256','prompt_image_sha256')]) or prompt.get('actor') not in {'user','agent'} or prompt.get('selection_cleared') is not False:
            errors.append('Retained prompt does not match the source record')
    except (ValueError, OSError, AttributeError):
        errors.append('Invalid retained prompt')
    inference = manifest.get('inference', {})
    if isinstance(inference, dict) and inference.get('actual_output_labels') != route.get('actual_output_labels'):
        errors.append('Inference labels must equal the routed model output labels')
    if isinstance(inference, dict) and inference.get('training_domain') != route.get('training_domain'):
        errors.append('Inference training domain must equal the routed domain')
    hashes = manifest.get('artifact_sha256', {})
    for name, relative in artifacts.items():
        if name == 'validation_evidence':
            continue
        file = safe_file(run_dir, relative)
        if relative and file is None:
            errors.append('Missing or unsafe artifact: ' + name)
        if file and (not isinstance(hashes,dict) or hashes.get(name) != sha256(file)):
            errors.append('Missing/mismatched artifact SHA-256: ' + name)
    preflight_path = safe_file(run_dir, artifacts.get('preflight'))
    if preflight_path:
        try:
            preflight = json.loads(preflight_path.read_text())
            if preflight.get('source_kind') != 'virtual_slide' or preflight.get('source', {}).get('prompt_id') != source.get('prompt_id') or preflight.get('source', {}).get('slide_sha256') != source.get('slide_sha256'):
                errors.append('Preflight is not bound to this virtual prompt and source digest')
            input_key = 'model_input_sha256' if wsi else 'native_roi_sha256'
            if preflight.get('source', {}).get(input_key) != source.get(input_key):
                errors.append('Preflight native input digest differs from the retained input')
            if preflight.get('source', {}).get('input_profile', 'native_roi') != source.get('input_profile', 'native_roi'):
                errors.append('Preflight input profile differs from the retained input')
            if isinstance(inference, dict) and (preflight.get('checkpoint', {}).get('sha256') != inference.get('checkpoint_sha256') or preflight.get('checkpoint', {}).get('path') != inference.get('checkpoint')):
                errors.append('Inference checkpoint must match the verified preflight checkpoint')
        except (ValueError,AttributeError):
            errors.append('Invalid virtual source binding in preflight')
    execution = safe_file(run_dir, artifacts.get('execution_record'))
    try:
        result = json.loads(execution.read_text()) if execution else {}
        errors.extend(validate_execution(result,source))
        if 'wsi_output_profile' in result and not wsi:
            errors.append('Unsupported named WSI output profile')
        for key in ('prompt_id', 'slide_sha256', 'model_input_sha256' if wsi else 'native_roi_sha256'):
            if result.get(key) != source.get(key):
                errors.append('Execution record source mismatch: ' + key)
        for key in ('model', 'checkpoint', 'checkpoint_sha256', 'training_domain', 'actual_output_labels'):
            if not isinstance(inference, dict) or not result.get(key) or result.get(key) != inference.get(key):
                errors.append('Execution record inference mismatch: ' + key)
        if result.get('completed') is not True or not result.get('preprocessing'):
            errors.append('Execution record requires completed inference and preprocessing evidence')
        if manifest.get('schema_version',0)>=6:
            from pathology_memory import verify_memory
            errors.extend(verify_memory(run_dir,manifest,source,result))
        else:
            created=datetime.fromisoformat(manifest.get('created_at','').replace('Z','+00:00'))
            if created.tzinfo is None or created>=MEMORY_REQUIRED_FROM:
                errors.append('New virtual runs require schema 6 and captured Agent Memory evidence; legacy direct-slide runners are not permitted')
        if wsi:
            from pathology_wsi import verify_wsi
            errors.extend(verify_wsi(run_dir, manifest, source, result))
    except (ValueError, OSError, AttributeError):
        errors.append('Invalid virtual execution record')
    if route.get('analysis_scope') == 'wsi':
        coverage = manifest.get('wsi_coverage', {})
        if not isinstance(coverage, dict):
            coverage = {}
        if coverage.get('model_coverage_verified') is not True:
            errors.append('wsi_coverage.model_coverage_verified must be true')
        for key in ('sampling_policy', 'exclusions', 'model_aggregation'):
            if not isinstance(coverage.get(key),str) or not coverage[key]:
                errors.append('wsi_coverage.' + key + ' must be documented')
        if safe_file(run_dir, artifacts.get('coverage_record')) is None:
            errors.append('WSI reporting requires a retained model coverage_record; browsing is insufficient')
