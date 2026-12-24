#!/usr/bin/env python3
"""Check run plans, verify model outputs, and assess performance.

This checks evidence consistency and measured performance, not clinical validity.
Run readiness and output provenance are checked separately from performance.
"""
from __future__ import annotations
import argparse, datetime as dt, fcntl, hashlib, json, math, os, shutil, sys
from pathlib import Path
from pathology_filehash import stable_filehash
import subprocess

DEFAULT_REGISTRY = Path(
    os.environ.get('OPENMHS_FAILURE_REGISTRY')
    or Path.home() / '.local' / 'state' / 'openmhs' / 'pathology' / 'failure-history.jsonl'
).expanduser()
METHOD_ROUTE = 'method_route.jsonl'
class GateError(ValueError): pass

def canonical(obj): return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
def digest(obj): return hashlib.sha256(canonical(obj)).hexdigest()
def filehash(path):
 try:return stable_filehash(path)
 except ValueError as exc:raise GateError(str(exc)) from exc
def need(condition, message):
 if not condition: raise GateError(message)
def text(value): return isinstance(value,str) and bool(value.strip())
def number(value): return type(value) in (int,float) and math.isfinite(value)
def read(path):
 try: return json.loads(Path(path).read_text())
 except (OSError,ValueError) as e: raise GateError(f'Cannot read evidence {Path(path).name}: {e}') from e
def now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def write_new(path, obj):
 with Path(path).open('x') as f: json.dump(obj,f,indent=2,allow_nan=False); f.write('\n')
def receipt(root, ref):
 need(isinstance(ref,dict),'Evidence reference must be an object')
 p=Path(ref.get('path','')); need(text(ref.get('path')) and not p.is_absolute() and '..' not in p.parts,'Evidence must be a relative file inside the run')
 q=(root/p).resolve(); need(q.is_relative_to(root.resolve()),'Evidence symlink escapes run')
 need(q.is_file() and filehash(q)==ref.get('sha256'),f'Evidence hash mismatch or missing: {p}')
 return q

def history(path):
 need(Path(path).is_file(),'Failure history is missing. Restore it or use init-history for a fresh installation.')
 rows=[];previous=None;ids=set()
 for line in Path(path).read_text().splitlines():
  try:r=json.loads(line)
  except ValueError as e:raise GateError('Failure registry contains invalid JSON') from e
  need(isinstance(r,dict),'Invalid failure record')
  claimed=r.pop('record_sha256',None)
  need(r.get('previous_sha256')==previous and digest(r)==claimed,'Failure history chain is corrupt')
  need(text(r.get('failure_id')) and r['failure_id'] not in ids,'Duplicate/missing failure ID')
  need(text(r.get('task_family')) and text(r.get('failure')),'Invalid failure record fields')
  r['record_sha256']=claimed;rows.append(r);ids.add(r['failure_id']);previous=claimed
 return rows

def initialize_history(path):
 path=Path(path)
 path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
 path.touch(mode=0o600,exist_ok=False)

def record_failure(path, payload):
 need(isinstance(payload,dict),'Failure must be an object')
 for k in ['failure_id','task_family','method_id','failure','evidence','next_action']:
  need(text(payload.get(k)),f'Failure needs {k}')
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 with path.open('a+') as f:
  fcntl.flock(f,fcntl.LOCK_EX)
  rows=history(path)
  need(payload['failure_id'] not in {r['failure_id'] for r in rows},'Failure ID already exists; history is append-only')
  r={**payload,'recorded_at':now(),'previous_sha256':rows[-1]['record_sha256'] if rows else None};r['record_sha256']=digest(r)
  f.write(json.dumps(r,sort_keys=True)+'\n');f.flush();os.fsync(f.fileno())
 return r

def review_token(row):
 return digest({'failure_id':row['failure_id']})

def redacted_history(path, task_family):
 rows=history(path)
 return {'task_family':task_family,'registry_head':rows[-1]['record_sha256'] if rows else None,
         'reviews':[{'failure_token':review_token(r),'review_required':True}
                    for r in rows if r['task_family']==task_family],
         'content_withheld':True,'guidance':'Use the approved GT-withheld handoff for diagnosis/change/test; tokens alone do not establish a review.'}


def route_fields(record, fields):
    for field in fields:
        need(text(record.get(field)), f'Method route needs {field}')


ROUTE_VERSION = 2
MATCH_FIELDS = ('label', 'boundary', 'tissue', 'stain', 'sampling', 'context', 'validation')
MATCH_STATES = ('matched', 'limited', 'missing', 'unknown')


def current_route(events):
    return events.get('selection', {}).get('route_version') == ROUTE_VERSION


def checkpoint_coverage(record, selection):
    review = record.get('endpoint_review')
    need(isinstance(review, dict) and review.keys() == selection['endpoints'].keys(),
         'Review checkpoint supervision separately for every selected endpoint')
    for endpoint, item in review.items():
        need(isinstance(item, dict), f'Checkpoint review needs an object for {endpoint}')
        need(all(item.get(field) in MATCH_STATES for field in MATCH_FIELDS),
             f'Checkpoint review needs label, boundary, tissue, stain, sampling, context and validation matches for {endpoint}')
        route_fields(item, ('training_labels', 'training_domain', 'validation_evidence',
                            'evidence', 'adaptation_candidate'))
        if not all(item[field] == 'matched' for field in MATCH_FIELDS):
            route_fields(item, ('limitation',))
        if usable_endpoint(item):
            route_fields(item, ('output_label',))
    need(record.get('exclusions') in ('clear', 'uncertain', 'blocked'),
         'Record checkpoint dataset exclusion status')
    route_fields(record, ('training_provenance', 'exclusion_evidence'))
    return review


def usable_endpoint(item):
    return (all(item.get(field) == 'matched' for field in ('label', 'boundary', 'stain', 'sampling', 'context'))
            and item.get('tissue') in ('matched', 'limited'))


def fully_matched(item):
    return all(item[field] == 'matched' for field in MATCH_FIELDS)


def checkpoint_usable(record):
    return (text(record.get('sha256')) and record.get('exclusions') != 'blocked'
            and any(usable_endpoint(item) for item in record.get('endpoint_review', {}).values()))


def checkpoint_limitations(record):
    return sorted(endpoint for endpoint, item in record.get('endpoint_review', {}).items()
                  if record.get('exclusions') != 'clear' or not fully_matched(item))


def endpoint_limitations(record, endpoint):
    item = record['endpoint_review'][endpoint]
    limitations = []
    if not fully_matched(item):
        limitations.append(item['limitation'])
    if record['exclusions'] != 'clear':
        limitations.append(record['exclusion_evidence'])
    return limitations


def proposal_limitations(proposal, checkpoint=None):
    return sorted(endpoint for endpoint, item in proposal.get('endpoint_plan', {}).items()
                  if item['strategy'] == 'unsupported' or (
                      item['strategy'] == 'retain' and checkpoint is not None
                      and endpoint in checkpoint_limitations(checkpoint)))


def accept_limitations(record, required):
    accepted = record.get('accepted_limitations', [])
    need(isinstance(accepted, list) and all(text(item) for item in accepted)
         and len(set(accepted)) == len(accepted) and sorted(accepted) == required,
         f'User decision must explicitly acknowledge these limited or unsupported endpoints: {required}')


def validate_current_checkpoint(record, selection):
    from pathology_setup import SHA256_RE

    review = checkpoint_coverage(record, selection)
    if record['status'] == 'compatible':
        need(record['exclusions'] == 'clear' and all(fully_matched(item) for item in review.values()),
             'A compatible checkpoint needs matched target-tissue and label evidence for every endpoint; investigate adaptation for any gap')
        need(record['output_labels'] == {key: item['output_label'] for key, item in review.items()},
             'Checkpoint output labels differ from the endpoint review')
    if record['status'] == 'unavailable':
        need(not record.get('sha256') and not any(usable_endpoint(item) for item in review.values()),
             'An unavailable checkpoint cannot provide verified usable endpoints')
    if record.get('sha256'):
        need(isinstance(record['sha256'], str) and SHA256_RE.fullmatch(record['sha256']),
             'Record a verified checkpoint SHA-256')
        route_fields(record, ('provenance',))


def validate_current_proposal(record, events):
    endpoint_plan = record.get('endpoint_plan')
    need(isinstance(endpoint_plan, dict) and endpoint_plan.keys() == events['selection']['endpoints'].keys(),
         'Adaptation research must account for every selected endpoint')
    datasets = record['datasets']
    for dataset in datasets:
        need(type(dataset.get('training_eligible')) is bool,
             'Record whether each investigated dataset is eligible for fitting')
        for concern in dataset['concerns']:
            need(type(concern.get('blocks_training')) is bool,
                 'Declare whether each dataset concern blocks fitting')
        need(not dataset['training_eligible'] or not any(c['blocks_training'] for c in dataset['concerns']),
             'A dataset with an unresolved fitting blocker cannot be training-eligible')
        endpoint_ids = dataset.get('endpoint_ids')
        need(isinstance(endpoint_ids, list) and all(key in endpoint_plan for key in endpoint_ids),
             'Map each dataset to the endpoints it can supervise')
    sources = [dataset['source'] for dataset in datasets]
    need(len(sources) == len(set(sources)), 'Use a unique source name for each dataset')
    for endpoint, item in endpoint_plan.items():
        need(isinstance(item, dict) and item.get('strategy') in ('adapt', 'retain', 'unsupported'),
             f'Choose adapt, retain or unsupported for {endpoint}')
        route_fields(item, ('evidence',))
        if item['strategy'] == 'adapt':
            matching = item.get('datasets')
            need(isinstance(matching, list) and matching and all(text(source) for source in matching),
                 f'Identify eligible supervision for {endpoint}')
            need(all(any(dataset['source'] == source and dataset['training_eligible']
                         and endpoint in dataset['endpoint_ids'] for dataset in datasets) for source in matching),
                 f'Adaptation for {endpoint} lacks eligible mapped supervision')
        elif item['strategy'] == 'retain':
            need(checkpoint_usable(events['checkpoint'])
                 and usable_endpoint(events['checkpoint']['endpoint_review'][endpoint]),
                 f'Cannot retain unsupported checkpoint endpoint {endpoint}')
        else:
            route_fields(item, ('limitation',))
    adapting = any(item['strategy'] == 'adapt' for item in endpoint_plan.values())
    need(adapting == (record.get('outcome') == 'viable'),
         'A viable adaptation must train at least one endpoint; blocked research cannot authorize fitting')


def route_status(events):
    if 'selection' not in events:
        return 'METHOD_SELECTION_REQUIRED'
    if current_route(events):
        selection_decision = events.get('selection_decision')
        if selection_decision is None:
            return 'WAITING_SELECTION_APPROVAL'
        if selection_decision['decision'] == 'stop':
            return 'ROUTE_STOPPED'
    if 'discovery' not in events:
        return 'CHECKPOINT_DISCOVERY_READY'
    if 'checkpoint' not in events:
        return 'CHECKPOINT_DISCOVERY_STARTED'
    checkpoint = events['checkpoint']
    if checkpoint['status'] in ('compatible', 'not_required'):
        if not current_route(events):
            return 'CHECKPOINT_RESOLVED'
        decision = events.get('checkpoint_decision')
        if decision is None:
            return 'WAITING_CHECKPOINT_DECISION'
        if decision['decision'] == 'use_existing':
            return 'CHECKPOINT_RESOLVED'
        if decision['decision'] == 'stop':
            return 'ROUTE_STOPPED'
    if 'proposal' not in events:
        return 'ADAPTATION_RESEARCH_REQUIRED'
    if current_route(events):
        if 'adaptation_decision' in events:
            decision = events['adaptation_decision']['decision']
            return {'use_existing': 'CHECKPOINT_RESOLVED', 'stop': 'ROUTE_STOPPED',
                    'keep_searching': 'ADAPTATION_SEARCH_CONTINUES'}[decision]
        if 'approval' not in events:
            return 'WAITING_ADAPTATION_DECISION'
        if 'adapted_checkpoint' not in events:
            return 'ADAPTATION_AUTHORIZED'
        if 'adapted_decision' not in events:
            return 'WAITING_ADAPTED_CHECKPOINT_DECISION'
        return ('ADAPTED_CHECKPOINT_RESOLVED' if events['adapted_decision']['decision'] == 'use_adapted'
                else 'ROUTE_STOPPED')
    if events['proposal'].get('outcome') == 'blocked':
        return 'ADAPTATION_BLOCKED'
    if 'approval' not in events:
        return 'WAITING_USER'
    return 'ADAPTATION_AUTHORIZED'


def validate_adaptation_proposal(record):
    # Earlier proposals have no research outcome or structured dataset review.
    outcome = record.get('outcome')
    need(outcome in (None, 'viable', 'blocked'), 'Adaptation outcome must be viable or blocked')
    if outcome == 'blocked':
        route_fields(record, ('search_summary', 'remaining_gap'))
        if 'verification_step' in record:
            route_fields(record, ('verification_step',))
    else:
        route_fields(record, ('method_id', 'approach', 'validation'))
        if outcome == 'viable':
            route_fields(record, ('starting_model', 'supported_scope', 'unsupported_scope'))
    datasets = record.get('datasets')
    need(isinstance(datasets, list) and (datasets or outcome == 'blocked'),
         'Describe the external supervision investigated')
    for dataset in datasets:
        need(isinstance(dataset, dict), 'Adaptation dataset evidence must be an object')
        route_fields(dataset, ('source', 'role', 'label_mapping', 'license', 'overlap'))
        if outcome is not None:
            route_fields(dataset, ('evidence',))
            concerns = dataset.get('concerns')
            need(isinstance(concerns, list), 'List dataset concerns, or use an empty list')
            for concern in concerns:
                need(isinstance(concern, dict), 'Dataset concern must be an object')
                route_fields(concern, ('finding', 'impact', 'resolution'))


def validate_route_event(root, events, stage, record):
    expected = {
        'METHOD_SELECTION_REQUIRED': 'selection',
        'CHECKPOINT_DISCOVERY_READY': 'discovery',
        'CHECKPOINT_DISCOVERY_STARTED': 'checkpoint',
        'ADAPTATION_RESEARCH_REQUIRED': 'proposal',
        'WAITING_USER': 'approval',
    }.get(route_status(events))
    if current_route(events):
        expected = {
            'WAITING_SELECTION_APPROVAL': 'selection_decision',
            'WAITING_CHECKPOINT_DECISION': 'checkpoint_decision',
            'WAITING_ADAPTATION_DECISION': ('approval', 'adaptation_decision'),
            'ADAPTATION_SEARCH_CONTINUES': 'proposal',
            'ADAPTATION_AUTHORIZED': ('training_execution', 'adapted_checkpoint'),
            'WAITING_ADAPTED_CHECKPOINT_DECISION': 'adapted_decision',
        }.get(route_status(events), expected)
    allowed = expected if isinstance(expected, tuple) else (expected,)
    need(stage in allowed,
         f'Cannot record {stage} while method route is {route_status(events)}')
    need(isinstance(record, dict), f'Method route {stage} must be an object')
    if stage == 'selection':
        from pathology_setup import task_intake
        request = read(receipt(root, record.get('task_intake')))
        task_intake(request)
        route_fields(record, ('model', 'method_id', 'method', 'scope', 'domain', 'preprocessing'))
        need(record.get('independent') is True,
             'Attest that selection used independent evidence before inspecting checkpoint inventory or prior runs')
        evidence = record.get('evidence')
        need(isinstance(evidence, list) and evidence, 'Cite independent model or dataset evidence')
        for item in evidence:
            need(isinstance(item, dict), 'Independent evidence needs a source and finding')
            route_fields(item, ('source', 'finding'))
        endpoints = record.get('endpoints')
        need(isinstance(endpoints, dict) and endpoints and
             all(text(key) and text(value) for key, value in endpoints.items()),
             'Declare each endpoint ID and its required label or boundary definition')
        for field in ('model_mpp', 'physical_context_um'):
            pair = record.get(field)
            need(isinstance(pair, list) and len(pair) == 2 and all(number(v) and v > 0 for v in pair),
                 f'Method route {field} needs a positive X/Y pair')
        if record.get('route_version') == ROUTE_VERSION:
            route_fields(record, ('target_organ', 'target_stain', 'starting_weights', 'task_head', 'adaptation_route'))
            labels = record.get('target_labels')
            need(isinstance(labels, dict) and labels.keys() == endpoints.keys()
                 and all(text(label) for label in labels.values()) and len(set(labels.values())) == len(labels),
                 'Declare a distinct target label for every endpoint, including each requested phenotype or structure')
            required = request.get('required_labels')
            need(isinstance(required, list) and all(text(label) for label in required)
                 and len(required) == len(set(required)) and set(required) == set(labels.values()),
                 'The selection must cover every individual required_label in the task intake')
            for key in ('organ', 'stain'):
                value = request.get(key)
                if text(value):
                    need(record['target_' + key].strip().casefold() == value.strip().casefold(),
                         f'Selected target {key} differs from the task intake')
    if stage == 'selection_decision':
        route_fields(record, ('user_authorization',))
        need(record.get('decision') in ('approve', 'stop'), 'Approve or stop the selected method')
    if stage == 'checkpoint':
        status = record.get('status')
        need(status in ('compatible', 'unavailable', 'incompatible', 'not_required'),
             'Declare the checkpoint discovery outcome')
        route_fields(record, ('evidence',))
        if status == 'compatible':
            from pathology_setup import SHA256_RE
            sha256 = record.get('sha256', '')
            need(isinstance(sha256, str) and SHA256_RE.fullmatch(sha256),
                 'Record the verified checkpoint SHA-256')
            route_fields(record, ('provenance',))
            labels = record.get('output_labels')
            need(isinstance(labels, dict) and labels.keys() == events['selection']['endpoints'].keys()
                 and all(text(value) for value in labels.values()),
                 'A compatible checkpoint must map actual labels for every independently selected endpoint')
        elif status != 'not_required':
            route_fields(record, ('shortfall',))
        if current_route(events) and status != 'not_required':
            validate_current_checkpoint(record, events['selection'])
    if stage == 'checkpoint_decision':
        route_fields(record, ('user_authorization',))
        need(record.get('decision') in ('use_existing', 'research', 'stop'), 'Choose existing checkpoint, research or stop')
        if events['checkpoint']['status'] == 'not_required':
            need(record['decision'] != 'research', 'A retrieval route without a checkpoint requires a new model selection for adaptation')
    if stage == 'proposal':
        validate_adaptation_proposal(record)
        if current_route(events):
            need(record.get('outcome') in ('viable', 'blocked'), 'Declare the adaptation research outcome')
            validate_current_proposal(record, events)
    if stage == 'approval':
        route_fields(record, ('user_authorization',))
        if current_route(events):
            need(events['proposal'].get('outcome') == 'viable', 'Blocked research cannot authorize fitting')
            accept_limitations(record, proposal_limitations(events['proposal'], events['checkpoint']))
    if stage == 'adaptation_decision':
        route_fields(record, ('user_authorization',))
        need(record.get('decision') in ('use_existing', 'keep_searching', 'stop'), 'Choose existing checkpoint, keep searching or stop')
        if record['decision'] == 'use_existing':
            need(checkpoint_usable(events['checkpoint']), 'No verified usable existing checkpoint is available')
            accept_limitations(record, checkpoint_limitations(events['checkpoint']))
    if stage == 'training_execution':
        need(record.get('exit_code') == 0 and isinstance(record.get('command'), list)
             and record['command'] and all(text(arg) for arg in record['command']),
             'Record a successful authorized fitting command')
    if stage == 'adapted_checkpoint':
        from pathology_setup import SHA256_RE
        need('training_execution' in events, 'Run authorized adaptation before recording its fitted checkpoint')
        need(text(record.get('sha256')) and SHA256_RE.fullmatch(record['sha256']), 'Record the fitted checkpoint SHA-256')
        route_fields(record, ('provenance',))
        training = read(receipt(root, record.get('training_record')))
        validation = read(receipt(root, record.get('validation_record')))
        for name, evidence in (('training_record', training), ('validation_record', validation)):
            need(isinstance(evidence, dict) and evidence.get('checkpoint_sha256') == record['sha256'],
                 f'{name} must bind the fitted checkpoint hash')
        planned = events['proposal']['endpoint_plan']
        adapting = sorted(key for key, item in planned.items() if item['strategy'] == 'adapt')
        sources = sorted({source for item in planned.values() if item['strategy'] == 'adapt' for source in item['datasets']})
        need(training.get('method_id') == events['proposal']['method_id']
             and training.get('adapted_endpoints') == adapting and training.get('training_sources') == sources,
             'Fitted training provenance differs from the approved endpoints or dataset sources')
        findings = validation.get('endpoints')
        need(isinstance(findings, dict) and findings.keys() == planned.keys() and all(text(value) for value in findings.values()),
             'Record validation evidence or its limitations for each selected endpoint')
        review = checkpoint_coverage(record, events['selection'])
        for endpoint, item in review.items():
            if events['proposal']['endpoint_plan'][endpoint]['strategy'] == 'unsupported':
                need(not usable_endpoint(item), f'Fitting cannot expand the approved scope to {endpoint}')
    if stage == 'adapted_decision':
        route_fields(record, ('user_authorization',))
        need(record.get('decision') in ('use_adapted', 'stop'), 'Accept or stop the adapted checkpoint')
        if record['decision'] == 'use_adapted':
            need(checkpoint_usable(events['adapted_checkpoint']), 'No verified usable adapted checkpoint is available')
            accept_limitations(record, checkpoint_limitations(events['adapted_checkpoint']))


def read_route(root, stream):
    events = {}
    previous = None
    for line in stream:
        row = json.loads(line)
        need(isinstance(row, dict), 'Invalid method route event')
        sha256 = row.pop('sha256', None)
        need(row.get('previous_sha256') == previous and digest(row) == sha256,
             'Method route history changed')
        stage, record = row['stage'], row['record']
        validate_route_event(root, events, stage, record)
        if stage == 'proposal' and route_status(events) == 'ADAPTATION_SEARCH_CONTINUES':
            events.pop('adaptation_decision')
        events[stage] = record
        previous = sha256
    return events, previous


def record_method_route(root, stage, record):
    root = Path(root).resolve()
    path = root / METHOD_ROUTE
    need(not path.is_symlink(), 'The method route must be a run-local file')
    need(stage == 'selection' or path.is_file(),
         'Record the independent method selection before checkpoint discovery')
    if stage == 'selection':
        need(isinstance(record, dict), 'Method selection must be an object')
        record = {**record, 'route_version': ROUTE_VERSION}
    with path.open('a+' if stage == 'selection' else 'r+', encoding='utf-8') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        events, previous = read_route(root, stream)
        if stage != 'discovery' or stage not in events:
            validate_route_event(root, events, stage, record)
            row = dict(stage=stage, record=record, previous_sha256=previous, recorded_at=now())
            stream.write(json.dumps({**row, 'sha256': digest(row)}, sort_keys=True) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
            if stage == 'proposal' and route_status(events) == 'ADAPTATION_SEARCH_CONTINUES':
                events.pop('adaptation_decision')
            events[stage] = record
        result = {'status': route_status(events), 'record': METHOD_ROUTE}
        if result['status'] == 'WAITING_SELECTION_APPROVAL':
            result.update(selection=events['selection'], decision_options=['Approve selection', 'Stop or revise selection'],
                          next_action='Present the complete label inventory, method, tissue, scale, and adaptation route to the user before discovery.')
        if result['status'] == 'WAITING_CHECKPOINT_DECISION':
            result.update(checkpoint=events['checkpoint'], decision_options=['Use existing checkpoint', 'Investigate adaptation', 'Stop'],
                          next_action='Present the verified label coverage and adaptation assessment before accepting the checkpoint.')
        if result['status'] == 'WAITING_ADAPTATION_DECISION':
            proposal, checkpoint = events['proposal'], events['checkpoint']
            options = ['Keep searching', 'Stop']
            if checkpoint_usable(checkpoint):
                options.insert(0, 'Use existing checkpoint with disclosed limitations')
            if proposal['outcome'] == 'viable':
                options.insert(0, 'Proceed with proposed adaptation')
            elif proposal.get('verification_step'):
                options.insert(0, 'Verify this dataset')
            result.update(proposal=proposal, checkpoint=checkpoint, decision_options=options,
                          unsupported_adaptation_endpoints=proposal_limitations(proposal, checkpoint),
                          existing_checkpoint_limitations=checkpoint_limitations(checkpoint),
                          next_action='Present each endpoint, missing supervision, candidate datasets, remaining limitations and user choices. Wait for the decision.')
        if result['status'] == 'WAITING_ADAPTED_CHECKPOINT_DECISION':
            checkpoint = events['adapted_checkpoint']
            result.update(checkpoint=checkpoint, limited_endpoints=checkpoint_limitations(checkpoint),
                          decision_options=(['Use adapted checkpoint', 'Stop or revise adaptation']
                                            if checkpoint_usable(checkpoint) else ['Stop or revise adaptation']),
                          next_action='Present the fitted checkpoint, per-endpoint validation and unresolved limitations before execution.')
        if result['status'] == 'ADAPTATION_SEARCH_CONTINUES':
            result['next_action'] = 'Continue research within the locked route and record a revised proposal; fitting still requires authorization.'
        if result['status'] == 'ADAPTATION_AUTHORIZED' and current_route(events):
            result['next_action'] = ('Complete authorized fitting stages and record the fitted checkpoint and validation.'
                                     if 'training_execution' in events else
                                     'Download and fit only the approved supervision using run-adaptation.')
        if result['status'] == 'ADAPTATION_RESEARCH_REQUIRED':
            result['next_action'] = ('Investigate full and partial adaptation. Record the proposal or blocked search '
                                     'and present the dataset findings in Codex chat.')
        if result['status'] in ('WAITING_USER', 'ADAPTATION_BLOCKED'):
            proposal = events['proposal']
            result['proposal'] = proposal
            result['checkpoint_shortfall'] = events['checkpoint']['shortfall']
            result['decision_options'] = ['Keep searching', 'Stop adaptation']
            result['next_action'] = 'Report the findings, their impact, and the available choices in Codex chat.'
            if result['status'] == 'WAITING_USER':
                result['decision_options'].insert(0, 'Proceed with this proposal')
                result['approval_request'] = (f"{result['checkpoint_shortfall']} {proposal['approach']} "
                                              'Would you like to proceed with this proposal, keep searching, '
                                              'or stop adaptation?')
            elif proposal.get('verification_step'):
                result['decision_options'].insert(0, 'Verify this dataset')
        return result


def require_adaptation_authorization(root):
    path = root / METHOD_ROUTE
    need(path.is_file() and not path.is_symlink(), 'No adaptation authorization is recorded')
    with path.open(encoding='utf-8') as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        events, _ = read_route(root, stream)
    status = route_status(events)
    need(current_route(events), 'New fitting requires an updated per-endpoint method route and user decisions')
    need(status == 'ADAPTATION_AUTHORIZED', f'Method route is {status}')
    return {'status': status, 'method_id': events['proposal']['method_id']}


def require_method_route(root, plan, *, new_plan=False):
    route = plan.get('method_route')
    need(isinstance(route, dict) and route.get('path') == METHOD_ROUTE,
         'New pathology execution requires an independently selected method route')
    with receipt(root, route).open(encoding='utf-8') as stream:
        events, _ = read_route(root, stream)
    if new_plan:
        need(current_route(events), 'New method plans require the current per-endpoint method selection and user decisions')
    status = route_status(events)
    resolved = ('CHECKPOINT_RESOLVED', 'ADAPTED_CHECKPOINT_RESOLVED') if current_route(events) else ('CHECKPOINT_RESOLVED', 'ADAPTATION_AUTHORIZED')
    need(status in resolved, f'Method route is {status}')
    selected = events['selection']
    need(selected['task_intake']['sha256'] == plan['task_intake']['sha256'],
         'Method route belongs to a different task intake')
    endpoints = {entry['id']: entry for entry in plan['endpoints']}
    need({key: entry['requested_finding'] for key, entry in endpoints.items()} == selected['endpoints'],
         'Plan endpoint definitions differ from the selected method route')
    scale = plan['scale']
    need(scale['model_mpp'] == selected['model_mpp']
         and all(actual >= minimum for actual, minimum in zip(scale['physical_context_um'], selected['physical_context_um'])),
         'Plan sampling or context differs from the independently selected requirements')
    checkpoint = events['checkpoint']
    if current_route(events):
        if status == 'ADAPTED_CHECKPOINT_RESOLVED':
            need(plan['purpose'] == 'adaptation' and plan['method_id'] == events['proposal']['method_id'],
                 'Plan differs from the authorized adaptation')
            checkpoint = events['adapted_checkpoint']
        else:
            need(plan['purpose'] == 'baseline' and plan['method_id'] == selected['method_id'],
                 'Plan differs from the independently selected method')
        if checkpoint.get('status') == 'not_required':
            need(plan['method_kind'] == 'retrieval' and not plan.get('inference_model'),
                 'This model-backed plan needs a compatible checkpoint')
            return
        weights = plan.get('inference_model')
        receipt(root, weights)
        need(weights['sha256'] == checkpoint['sha256'], 'Plan uses a different checkpoint')
        limitations = checkpoint_limitations(checkpoint)
        for key, entry in endpoints.items():
            review = checkpoint['endpoint_review'][key]
            need(entry['supported'] == usable_endpoint(review), f'Plan support differs from verified endpoint coverage for {key}')
            if entry['supported']:
                need(entry['output_label'] == review['output_label'], f'Plan output label differs from verified checkpoint for {key}')
            if key in limitations:
                need(text(entry.get('limitation')), f'Plan must disclose the accepted limitation for {key}')
                need(all(value in entry['limitation'] for value in endpoint_limitations(checkpoint, key)),
                     f'Plan limitation differs from the accepted checkpoint review for {key}')
        return
    if status == 'ADAPTATION_AUTHORIZED':
        need(plan['purpose'] == 'adaptation' and plan['method_id'] == events['proposal']['method_id'],
             'Plan differs from the authorized adaptation')
        receipt(root, plan.get('inference_model'))
    else:
        need(plan['purpose'] == 'baseline' and plan['method_id'] == selected['method_id'],
             'Plan differs from the independently selected method')
        if checkpoint['status'] == 'compatible':
            need(all(entry['supported'] and entry['output_label'] == checkpoint['output_labels'][key]
                     for key, entry in endpoints.items()),
                 'Plan does not deliver the verified checkpoint labels')
            weights = plan.get('inference_model')
            receipt(root, weights)
            need(weights['sha256'] == checkpoint['sha256'], 'Plan uses a different checkpoint')
        else:
            need(plan['method_kind'] == 'retrieval' and not plan.get('inference_model'),
                 'This model-backed plan needs a compatible checkpoint')


def validate_plan(plan, root, rows, *, for_execution=False, new_plan=False):
 need(isinstance(plan,dict) and plan.get('schema_version')==1,'Method plan schema_version must be 1')
 for k in ['task_family','query','source_digest','method_id','purpose']:
  need(text(plan.get(k)),f'Plan needs {k}')
 routed=require_task_intake(plan,root) if for_execution or plan.get('task_intake') is not None else None
 if routed and routed['region_proposal_required']:
  from pathology_region_proposal import validate_plan as validate_region_plan
  validate_region_plan(plan,routed['region_proposal_full_review_required'])
 need(plan['purpose'] in ['baseline','adaptation'],'Purpose must be baseline or adaptation')
 need(plan.get('method_kind') in ['retrieval','trained_endpoint'],'Unknown method kind')
 recipe=receipt(root,plan.get('recipe'));need(recipe.stat().st_size>0,'Empty recipe')
 endpoints=plan.get('endpoints');need(isinstance(endpoints,list) and endpoints,'Requested endpoints are required')
 ids=[]
 for e in endpoints:
  need(isinstance(e,dict) and text(e.get('id')) and text(e.get('requested_finding')),'Endpoint needs ID and requested finding')
  need(type(e.get('supported')) is bool,'Endpoint support must be explicit')
  if e['supported']:
   need(text(e.get('output_label')),'Supported endpoint needs an actual model label')
  else:need(text(e.get('limitation')),'Unsupported endpoint needs an exact limitation')
  ids.append(e['id'])
 need(len(set(ids))==len(ids),'Duplicate endpoint IDs')
 relevant=[r for r in rows if r['task_family']==plan['task_family']]
 scale=plan.get('scale',{})
 for k in ['capture_mpp','model_mpp','physical_context_um']:
  v=scale.get(k);need(isinstance(v,list) and len(v)==2 and all(number(x) and x>0 for x in v),f'Scale needs finite positive pair: {k}')
 need(all(scale['model_mpp'][i]>=scale['capture_mpp'][i] for i in (0,1)),'Final tensor would imply detail finer than captured pixels')
 receipt(root,scale.get('evidence'))
 if for_execution or plan.get('method_route') is not None:
  require_method_route(root,plan,new_plan=new_plan)
 return relevant

def freeze(root, plan_path, registry):
 root=Path(root);root.mkdir(parents=True,exist_ok=True);plan=read(plan_path);rows=history(registry)
 route=root/METHOD_ROUTE
 if route.is_file():plan['method_route']={'path':METHOD_ROUTE,'sha256':filehash(route)}
 if isinstance(plan,dict) and isinstance(plan.get('region_proposal'),dict):
  from pathology_region_proposal import MASK_OVERLAY
  plan['region_proposal'].setdefault('visualization',MASK_OVERLAY)
 relevant=validate_plan(plan,root,rows,for_execution=True,new_plan=True)
 frozen={'schema_version':1,'frozen_at':now(),'plan':plan,'plan_sha256':digest(plan),'failure_ids':[r['failure_id'] for r in relevant],'registry_head':rows[-1]['record_sha256'] if rows else None}
 write_new(root/'method_plan.frozen.json',frozen);return frozen

def require_task_intake(plan,root):
 """All new execution needs intake; old receipts remain auditable, not launchable."""
 need(isinstance(plan.get('task_intake'),dict),'New pathology execution requires task_intake')
 from pathology_setup import task_intake
 routed=task_intake(read(receipt(Path(root),plan['task_intake'])))
 need(routed['query']==plan.get('query') and routed['source_digest']==plan.get('source_digest'),
      'Task intake query/source differs from plan')
 return routed

def prediction_rows(root,ref):
 rows=read(receipt(root,ref));need(isinstance(rows,list) and rows,'Empty predictions')
 ids=set()
 for r in rows:
  need(isinstance(r,dict) and text(r.get('id')) and text(r.get('patient')),'Prediction needs sample and patient IDs')
  need(r['id'] not in ids,'Duplicate sample ID');ids.add(r['id'])
  need(type(r.get('label')) is int and r['label'] in (0,1),'Binary GT must be explicit, 0 or 1')
  need(number(r.get('score')),'Prediction score must be finite')
 need({r['label'] for r in rows}=={0,1},'Evaluation needs both classes')
 return rows

def metrics(rows,threshold):
 pos=[r for r in rows if r['label']==1];neg=[r for r in rows if r['label']==0]
 # Patient-balanced pairwise AUC and threshold metrics avoid overweighting large patients.
 counts={}
 for r in rows: counts[(r['patient'],r['label'])]=counts.get((r['patient'],r['label']),0)+1
 weights=lambda r:1/counts[(r['patient'],r['label'])]
 wp=sum(map(weights,pos));wn=sum(map(weights,neg))
 auc=sum(weights(p)*weights(n)*(1 if p['score']>n['score'] else .5 if p['score']==n['score'] else 0) for p in pos for n in neg)/(wp*wn)
 sensitivity=sum(weights(r)*(r['score']>=threshold) for r in pos)/wp
 specificity=sum(weights(r)*(r['score']<threshold) for r in neg)/wn
 return {'auc':auc,'sensitivity':sensitivity,'specificity':specificity,'balanced_accuracy':(sensitivity+specificity)/2}

def check(root,registry,*,for_execution=True):
 root=Path(root);frozen=read(root/'method_plan.frozen.json');plan=frozen.get('plan')
 need(digest(plan)==frozen.get('plan_sha256'),'Frozen plan changed')
 rows=history(registry);validate_plan(plan,root,rows,for_execution=for_execution)
 need(frozen.get('registry_head') is None or frozen['registry_head'] in {r['record_sha256'] for r in rows},'Failure history was truncated or replaced since plan freeze')
 return {'status':'RUN_READY','plan_sha256':frozen['plan_sha256']}


def evaluate(root, frozen):
 """Check that evidence supports an independent comparison and calculate its metrics."""
 plan=frozen['plan']
 declared=plan.get('evaluation',{})
 need(declared.get('split_unit')=='patient','Patient-disjoint evaluation must be declared')
 budget=declared.get('max_trials')
 need(type(budget) is int and 0<budget<=100,'A bounded evaluation budget must be declared')
 need(type(declared.get('require_fresh_test')) is bool,'Declare the prior-test exposure policy')
 criteria=declared.get('criteria')
 need(isinstance(criteria,list) and criteria,'Declare evaluation criteria before testing')
 endpoint_ids={e['id'] for e in plan['endpoints']}
 for c in criteria:
  need(c.get('endpoint') in endpoint_ids and c.get('metric') in ['auc','sensitivity','specificity','balanced_accuracy','delta_auc'],'Unknown evaluation criterion')
  need(c.get('operator') in ['>=','<='] and number(c.get('threshold')) and text(c.get('rationale')),'Invalid evaluation criterion')
 ev=read(root/'method_evaluation.json')
 need(ev.get('plan_sha256')==frozen['plan_sha256'],'Evaluation is not bound to the frozen plan')
 need(ev.get('registry_head_at_freeze')==frozen['registry_head'],'Evaluation uses a different failure-history snapshot')
 try:need(dt.datetime.fromisoformat(ev['started_at'])>=dt.datetime.fromisoformat(frozen['frozen_at']),'Evaluation predates the frozen criteria')
 except (ValueError,KeyError,TypeError):raise GateError('Evaluation timestamps must be valid ISO timestamps')
 need(type(ev.get('trials_used')) is int and 0<ev['trials_used']<=plan['evaluation']['max_trials'],'Improvement budget exceeded')
 need(ev.get('target_gt_used_for_tuning') is False,'Target GT tuning cannot count as independent validation')
 need(ev.get('test_used_for_selection') is False,'Test set used for model selection')
 need(type(ev.get('prior_test_exposure')) is bool,'Prior test exposure must be disclosed')
 if plan['evaluation']['require_fresh_test']:need(not ev['prior_test_exposure'],'Fresh independent test required; previously examined test is development evidence')
 splits=ev.get('patients',{});sets=[]
 for k in ['train','calibration','test']:
  v=splits.get(k);need(isinstance(v,list) and v and all(text(x) for x in v) and len(set(v))==len(v),f'Missing or duplicate {k} patients');sets.append(set(v))
 need(not (sets[0]&sets[1] or sets[0]&sets[2] or sets[1]&sets[2]),'Patient leakage between train/calibration/test')
 receipt(root,ev.get('trained_model'))
 if plan.get('inference_model'):
  need(ev['trained_model']['sha256']==plan['inference_model']['sha256'],'Evaluation uses different weights from the frozen method')
 cal=read(receipt(root,ev.get('calibration_record')))
 need(cal.get('plan_sha256')==frozen['plan_sha256'] and cal.get('selected_before_test') is True,'Calibration must bind the plan and precede test evaluation')
 need(dt.datetime.fromisoformat(cal['selected_at'])<=dt.datetime.fromisoformat(ev['started_at']),'Threshold selection occurred after test evaluation began')
 need(cal.get('trained_model_sha256')==ev['trained_model']['sha256'],'Calibration refers to a different trained model')
 results={};issues=[]
 for endpoint in plan['endpoints']:
  if not endpoint['supported']:continue
  e=ev.get('endpoints',{}).get(endpoint['id']);need(isinstance(e,dict),f'Missing evaluation for {endpoint["id"]}')
  need(text(endpoint.get('validation_label')) and e.get('label')==endpoint['validation_label'],'Evaluation reference label does not match the requested endpoint')
  test=prediction_rows(root,e.get('predictions'));need({r['patient'] for r in test}<=sets[2],'Prediction patients are not in the test split')
  need(number(e.get('threshold')),'Decision threshold must be finite')
  need(cal.get('thresholds',{}).get(endpoint['id'])==e['threshold'],'Test threshold differs from frozen calibration threshold')
  m=metrics(test,e['threshold'])
  if e.get('baseline_predictions'):
   baseline=prediction_rows(root,e['baseline_predictions'])
   need({(r['id'],r['patient'],r['label']) for r in baseline}=={(r['id'],r['patient'],r['label']) for r in test},'Baseline comparison uses different cases or labels')
   m['baseline_auc']=metrics(baseline,e['threshold'])['auc']
   m['delta_auc']=m['auc']-m['baseline_auc']
   if m['delta_auc']<0:
    issues.append(f"{endpoint['id']} AUROC {m['auc']:.3f} is below the matched baseline {m['baseline_auc']:.3f}")
  results[endpoint['id']]=m
  criteria=[c for c in plan['evaluation']['criteria'] if c['endpoint']==endpoint['id']]
  need(criteria,f'No acceptance criteria for {endpoint["id"]}')
  for c in criteria:
   value=m.get(c['metric']);need(value is not None,'Missing measured criterion: '+c['metric'])
   ok=value>=c['threshold'] if c['operator']=='>=' else value<=c['threshold']
   if not ok:
    issues.append(f"Failed criterion {endpoint['id']}.{c['metric']}: {value:.6f} {c['operator']} {c['threshold']}")
 if plan.get('failure_reviews') and not any(c['metric']=='delta_auc' and c['operator']=='>=' and c['threshold']>0 for c in declared['criteria']):
  issues.append('A previously failed method needs a matched-baseline improvement criterion')
 return results,issues


def assess(root, registry=None):
 """Report performance and an improvement plan independently of result availability."""
 if registry is None:registry=DEFAULT_REGISTRY
 root=Path(root)
 decision=check(root,registry,for_execution=False)
 frozen=read(root/'method_plan.frozen.json')
 plan=frozen['plan']
 limitations=[f"{e['id']}: {e['limitation']}" for e in plan['endpoints'] if text(e.get('limitation'))]
 scale=plan['scale']
 low,high=scale.get('validated_min_mpp'),scale.get('validated_max_mpp')
 if all(isinstance(v,list) and len(v)==2 and all(number(x) and x>0 for x in v) for v in (low,high)):
  if any(not lo<=value<=hi for lo,value,hi in zip(low,scale['model_mpp'],high)):
   limitations.append('Model input is outside the declared evaluation scale')
 else:
  limitations.append('The evaluated input scale is not documented')
 for endpoint in plan['endpoints']:
  if not endpoint['supported']:continue
  try:receipt(root,endpoint.get('compatibility_evidence'))
  except GateError as e:limitations.append(f"{endpoint['id']}: {e}")
 manifest_path=root/'pathology_manifest.json'
 if manifest_path.is_file():
  manifest=read(manifest_path)
  route=manifest.get('routing',{})
  if route.get('compatible') is False or route.get('decision')=='available_model':
   limitations.append(route.get('limitations') or 'The chosen model has limited validation')
  missing=set(route.get('target_labels',[]))-set(route.get('actual_output_labels',[]))
  if missing:limitations.append('Labels outside the model output: '+', '.join(sorted(missing)))
  review=manifest.get('overlay_review') or {}
  overlay_sha=manifest.get('artifact_sha256',{}).get('overlay')
  if review and overlay_sha and review.get('overlay_sha256')!=overlay_sha:
   limitations.append('The overlay review describes a different output')
  elif not manifest.get('quality_checks',{}).get('overlay_qc_passed'):
   limitations.append(review.get('notes') or 'Prediction and overlay quality review is pending')
 reviews=plan.get('failure_reviews') or []
 reviews=[review for review in reviews if isinstance(review,dict)] if isinstance(reviews,list) else []
 relevant=[r for r in history(registry) if r['task_family']==plan['task_family']]
 unreviewed=[r for r in relevant if not any(
     review.get('failure_id')==r['failure_id'] or review.get('failure_token')==review_token(r)
     for review in reviews)]
 if unreviewed:limitations.append(f'{len(unreviewed)} related failure(s) need review')
 steps=[review['change']+' Then test: '+review['test'] for review in reviews
        if text(review.get('change')) and text(review.get('test'))]
 record=root/'method_evaluation.json'
 results={}
 if not record.is_file():
  status='NOT_EVALUATED'
  limitations.append('No independent evaluation is recorded')
  steps.append('Collect reference labels, set the operating rule on patient-disjoint calibration data, and evaluate frozen predictions on a separate test cohort.')
 else:
  try:
   results,issues=evaluate(root,frozen)
   limitations.extend(issues)
   status='NEEDS_IMPROVEMENT' if limitations else 'MEETS_TARGETS'
   if issues:steps.append('Investigate the missed criteria, compare a targeted change against the frozen baseline on matching cases, and test the selected method on untouched patients.')
  except (GateError,KeyError,TypeError,ValueError,AttributeError) as exc:
   limitations.append(str(exc))
   status='INSUFFICIENT_EVIDENCE'
   steps.append('Correct the evaluation evidence and repeat the independent check with frozen weights and cutoffs.')
 if unreviewed:steps.append('Review the related failure records and use them to select the next bounded comparison.')
 if limitations and not steps:steps.append('Address the recorded limitations and verify the change on a held-out cohort.')
 return {'status':status,'plan_sha256':decision['plan_sha256'],'metrics':results,
         'limitations':limitations,'next_steps':steps}


def improvement_summary(root, registry=None):
 """Keep optional assessment problems out of the result-serving path."""
 try:
  return assess(root, registry)
 except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
  return {'status':'INSUFFICIENT_EVIDENCE','metrics':{},'limitations':[str(exc)],
          'next_steps':['Correct the assessment records and rerun the improvement assessment.']}


def verify_result(run, result_ref, worker_ref, registry):
    """Bind an unchanged result to its worker receipts and frozen plan."""
    run = Path(run).resolve()
    decision = check(run, registry, for_execution=False)
    frozen = read(run / 'method_plan.frozen.json')
    plan = frozen['plan']
    result = receipt(run, result_ref)
    worker_path = receipt(run, worker_ref)
    worker = read(worker_path)
    need(worker.get('completed') is True and worker.get('isolation') == 'landlock+seccomp'
         and worker.get('network_access') is False, 'Result needs completed isolated model inference')
    need(worker.get('source_digest') == plan['source_digest'], 'Result worker source mismatch')
    need(worker.get('method_gate', {}).get('plan_sha256') == frozen['plan_sha256'], 'Result worker plan mismatch')
    adapter = receipt(run, plan.get('inference_adapter'))
    model = receipt(run, plan.get('inference_model'))
    need(worker.get('adapter_sha256') == filehash(adapter), 'Result adapter mismatch')
    need(worker.get('inference_model_sha256') == filehash(model), 'Result trained model mismatch')
    memory = receipt(run, worker.get('input_receipt'))
    need(filehash(memory) == worker.get('memory_receipt_sha256'), 'Result memory receipt mismatch')
    from pathology_memory import verify_bundle
    verify_bundle(memory, plan['source_digest'])
    need(result.is_relative_to(worker_path.parent), 'Result is outside worker output')
    name = result.relative_to(worker_path.parent).as_posix()
    need(worker.get('output_files', {}).get(name) == filehash(result),
         'Result was not produced by the model worker or changed after inference')
    return dict(status='INFERENCE_BOUND', result_sha256=filehash(result),
                plan_sha256=decision['plan_sha256'])


def verify_manifest_result(run, manifest, errors):
    try:
        artifacts = manifest.get('artifacts', {})
        # A capture receipt or a self-declared completed flag is never enough.
        def ref(name):
            value = artifacts.get(name)
            need(isinstance(value, str) and value, 'Missing result artifact: ' + name)
            path = (Path(run) / value).resolve()
            need(path.is_relative_to(Path(run).resolve()), 'Result artifact escapes run')
            return dict(path=value, sha256=filehash(path))
        worker_ref = ref('memory_worker')
        verify_result(run, ref('result'), worker_ref, DEFAULT_REGISTRY)
        worker_path = receipt(Path(run), worker_ref)
        worker = read(worker_path)
        products = ['prediction', 'overlay']
        if artifacts.get('report'):
            products.append('report')
        for name in products:
            artifact = receipt(Path(run), ref(name))
            need(artifact.is_relative_to(worker_path.parent), 'Published artifact is outside worker output')
            relative = artifact.relative_to(worker_path.parent).as_posix()
            need(worker.get('output_files', {}).get(relative) == filehash(artifact),
                 'Published artifact is not an unchanged model-worker product: ' + name)
    except (GateError, OSError, ValueError, KeyError, TypeError) as exc:
        errors.append('model_result: ' + str(exc))


def verify_method(root, errors, manifest=None):
 try:
  decision=check(root,DEFAULT_REGISTRY,for_execution=False)
  if manifest is not None:
   frozen=read(Path(root)/'method_plan.frozen.json')
   plan=frozen['plan']
   need(manifest.get('method_plan_sha256')==decision['plan_sha256'],'Manifest is not bound to the frozen method plan')
   need(manifest.get('routing',{}).get('requested_endpoints')==[e['requested_finding'] for e in plan['endpoints']],'Report endpoint scope differs from the frozen plan')
   labels=manifest.get('inference',{}).get('actual_output_labels',[])
   need(all(e['output_label'] in labels for e in plan['endpoints'] if e['supported']),'Report labels differ from the declared model labels')
   model=receipt(Path(root),plan.get('inference_model'))
   inference=manifest.get('inference',{})
   need(inference.get('trained_artifact_sha256',inference.get('checkpoint_sha256'))==filehash(model),'Report model differs from frozen weights')
   source_ref=manifest.get('artifacts',{}).get('source_record')
   if source_ref:
    need(read(Path(root)/source_ref).get('slide_sha256')==plan['source_digest'],'Frozen method plan belongs to a different source')
   else:need(manifest.get('source_digest')==plan['source_digest'],'Report source differs from method plan')
   if plan.get('task_intake') is not None:
    routed=require_task_intake(plan,root)
    if routed['region_proposal_required']:
     from pathology_region_proposal import verify
     arm='full' if routed['region_proposal_full_review_required'] else 'model_only'
     verify(root,frozen,DEFAULT_REGISTRY,arm)
 except (GateError,OSError,ValueError,KeyError,TypeError,IndexError,ImportError) as e:errors.append('run_provenance: '+str(e))

def main(argv=None):
 p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
 for name,help_text in (
     ('select-method','Record independent method requirements before discovery'),
     ('decide-selection','Record the user decision on the proposed model and complete label inventory'),
     ('discover-checkpoint','Authorize and optionally run checkpoint discovery'),
     ('record-checkpoint','Record the checked checkpoint or why it falls short'),
     ('decide-checkpoint','Record whether the user accepts a compatible checkpoint or requests adaptation research'),
     ('propose-adaptation','Record an adaptation proposal or a blocked search and return user choices'),
     ('authorize-adaptation','Record the user’s explicit authorization for the proposal'),
     ('decide-adaptation','Record the decision to use limited existing weights, keep searching or stop'),
     ('run-adaptation','Run a fitting command only after adaptation is authorized'),
     ('record-adapted-checkpoint','Verify coverage and evidence for the fitted checkpoint before acceptance'),
     ('decide-adapted-checkpoint','Record the user decision on the final fitted checkpoint'),
 ):
  command=sub.add_parser(name,help=help_text)
  command.add_argument('--run-dir',type=Path,required=True)
  if name=='select-method':command.add_argument('--request',type=Path,required=True)
  if name in ('select-method','record-checkpoint','propose-adaptation','record-adapted-checkpoint'):
   command.add_argument('--record',type=Path,required=True)
  decisions = {'decide-selection': ['approve','stop'], 'decide-checkpoint': ['use_existing','research','stop'],
               'decide-adaptation': ['use_existing','keep_searching','stop'],
               'decide-adapted-checkpoint': ['use_adapted','stop']}
  if name in decisions:command.add_argument('--decision',choices=decisions[name],required=True)
  if name=='authorize-adaptation' or name in decisions:command.add_argument('--approval',required=True)
  if name in ('authorize-adaptation','decide-adaptation','decide-adapted-checkpoint'):
   command.add_argument('--accept-limitation',action='append',default=[],help='Endpoint ID whose disclosed limitation the user accepts; repeat for each')
  if name=='discover-checkpoint':
   command.add_argument('lookup',nargs=argparse.REMAINDER,help='Optional discovery command after --')
  if name=='run-adaptation':
   command.add_argument('training',nargs=argparse.REMAINDER,help='Fitting command after --')
 for command in ['freeze','check','assess','publish','init-history','record-failure','verify-result','verify-region-proposal','review-history']:
  q=sub.add_parser(command);q.add_argument('--registry',type=Path,default=DEFAULT_REGISTRY)
  if command=='init-history':continue
  if command=='record-failure':q.add_argument('--record',type=Path,required=True);continue
  if command=='review-history':q.add_argument('--task-family',required=True);continue
  q.add_argument('--run-dir',type=Path,required=True)
  if command=='freeze':q.add_argument('--plan',type=Path,required=True)
  if command=='verify-result':
   q.add_argument('--result',required=True,help='Hash-bound result reference JSON')
   q.add_argument('--worker',required=True,help='Hash-bound worker reference JSON')
  if command=='verify-region-proposal':q.add_argument('--arm',choices=['model_only','full','plain'])
  if command=='publish':q.add_argument('--artifact',required=True);q.add_argument('--destination',type=Path,required=True)
 a=p.parse_args(argv)
 try:
  if a.command=='select-method':
   root=a.run_dir.resolve()
   request=a.request.resolve()
   need(request.is_relative_to(root),'Keep the task request inside the run directory')
   selection=read(a.record)
   need(isinstance(selection,dict),'Method selection must be an object')
   selection['task_intake']={'path':request.relative_to(root).as_posix(),'sha256':filehash(request)}
   result=record_method_route(root,'selection',selection)
  elif a.command=='discover-checkpoint':
   result=record_method_route(a.run_dir,'discovery',{})
   lookup=a.lookup[1:] if a.lookup[:1]==['--'] else a.lookup
   if lookup:
    print(json.dumps(result),file=sys.stderr,flush=True)
    return subprocess.run(lookup,check=False).returncode
  elif a.command=='record-checkpoint':
   result=record_method_route(a.run_dir,'checkpoint',read(a.record))
  elif a.command in ('decide-selection','decide-checkpoint','decide-adaptation','decide-adapted-checkpoint'):
   stage={'decide-selection':'selection_decision','decide-checkpoint':'checkpoint_decision',
          'decide-adaptation':'adaptation_decision','decide-adapted-checkpoint':'adapted_decision'}[a.command]
   result=record_method_route(a.run_dir,stage,dict(decision=a.decision,user_authorization=a.approval,
                                                  accepted_limitations=getattr(a,'accept_limitation',[])))
  elif a.command=='propose-adaptation':
   result=record_method_route(a.run_dir,'proposal',read(a.record))
  elif a.command=='authorize-adaptation':
   result=record_method_route(a.run_dir,'approval',{'user_authorization':a.approval,'accepted_limitations':a.accept_limitation})
  elif a.command=='run-adaptation':
   result=require_adaptation_authorization(a.run_dir.resolve())
   training=a.training[1:] if a.training[:1]==['--'] else a.training
   need(training,'Supply a fitting command after --')
   print(json.dumps(result),file=sys.stderr,flush=True)
   exit_code=subprocess.run(training,check=False).returncode
   if exit_code:return exit_code
   result=record_method_route(a.run_dir,'training_execution',{'command':training,'exit_code':0})
  elif a.command=='record-adapted-checkpoint':
   result=record_method_route(a.run_dir,'adapted_checkpoint',read(a.record))
  elif a.command=='init-history':
   initialize_history(a.registry)
   result={'status':'INITIALIZED','registry':str(a.registry)}
  elif a.command=='record-failure':result=record_failure(a.registry,read(a.record))
  elif a.command=='review-history':result=redacted_history(a.registry,a.task_family)
  elif a.command=='freeze':
   frozen=freeze(a.run_dir,a.plan,a.registry)
   result={k:frozen[k] for k in ('schema_version','frozen_at','plan_sha256','registry_head')}
  elif a.command=='verify-result':
   result=verify_result(a.run_dir,read(a.result),read(a.worker),a.registry)
  elif a.command=='verify-region-proposal':
   from pathology_region_proposal import verify
   check(a.run_dir,a.registry,for_execution=False)
   frozen=read(a.run_dir/'method_plan.frozen.json')
   routed=require_task_intake(frozen['plan'],a.run_dir)
   need(routed['region_proposal_required'],'The frozen intake does not route a region proposal')
   arm=a.arm or ('full' if routed['region_proposal_full_review_required'] else 'model_only')
   result=verify(a.run_dir,frozen,a.registry,arm)
  elif a.command=='assess':result=improvement_summary(a.run_dir,a.registry)
  else:
   result=check(a.run_dir,a.registry,for_execution=a.command=='check')
   if a.command=='publish':
    from pathology_intake import verify_run
    need(verify_run(a.run_dir)==0,'Result provenance could not be verified')
    ref=read(a.run_dir/'publication_artifacts.json').get(a.artifact);source=receipt(a.run_dir,ref)
    # Never replace a historical final result.
    with source.open('rb') as src,a.destination.open('xb') as dst:shutil.copyfileobj(src,dst)
    result['published']=str(a.destination)
    result['improvement']=improvement_summary(a.run_dir,a.registry)
  print(json.dumps(result,indent=2));return 0
 except (GateError,OSError,ValueError,KeyError,TypeError,IndexError,ImportError) as e:
  print(json.dumps({'status':'BLOCKED','reason':str(e)}));return 1
if __name__=='__main__':raise SystemExit(main())
