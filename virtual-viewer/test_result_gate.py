"""Synthetic regression for manual-export / chat-authored result bypass."""
import json
import contextlib
import io
import shutil
import sys
import unittest
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
import test_memory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from test_pathology_method_gate import fixture, evidence, route_fixture, trial_fixture
from skills import required_documents
import pathology_method_gate as gate
from pathology_method_gate import verify_result
from analysis_status import result_file


class ResultBoundaryTests(unittest.TestCase):
    setUp = test_memory.MemoryTests.setUp
    tearDown = test_memory.MemoryTests.tearDown

    def test_exact_manual_export_bypass_and_agent_note_are_rejected(self):
        self.memory.move(self.sid, [500,375])
        self.memory.capture(self.sid)
        run = self.store.root / 'runs' / 'manual_bypass'
        run.mkdir(parents=True)
        exported = self.memory.export(self.sid, [0, 0, 100, 100], [.5, .5], run / 'memory')
        self.assertFalse(exported['pathology_result_allowed'])
        ref = evidence(run, 'result.json', dict(status='exploratory_unvalidated',
            trained_model_inference=False, score=0.9))
        registry = run / 'synthetic_registry.jsonl'; registry.touch()
        with self.assertRaises(gate.GateError):
            verify_result(run, ref, {}, registry)
        evidence(run, 'case_status.json', dict(slide_id=self.sid, result_verified=True))
        with self.assertRaises(ValueError):
            result_file(self.store, self.sid, run.name, 'report')
        response = self.client.post(f'/api/agent/slides/{self.sid}/selection',
            json={'bounds':[0,0,100,100], 'note':'Best dysplasia candidate; unvalidated'}, headers=self.headers)
        self.assertEqual(response.status_code, 403)
        with self.assertRaises(PermissionError):
            self.store.freeze(self.sid, [0,0,100,100], 'agent', 'Best dysplasia region')
        response = self.client.post(f'/api/agent/slides/{self.sid}/selection',
            json={'bounds':[0,0,100,100]}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        saved = self.store.prompt(response.json['id'])
        self.assertEqual(saved['artifact_role'], 'acquisition_input')
        self.assertFalse(saved['pathology_result_allowed'])

    def bound_fixture(self):
        self.memory.move(self.sid, [500,375])
        self.memory.capture(self.sid)
        run = self.root / 'method'; run.mkdir()
        registry = run / 'synthetic_registry.jsonl'; registry.touch()
        plan, _ = fixture(run, registry)
        plan['source_digest'] = self.sid
        plan['purpose'] = 'baseline'
        request = gate.read(run / 'task_request.json')
        request['source_digest'] = self.sid
        plan['task_intake'] = evidence(run, 'task_request.json', request)
        plan['inference_adapter'] = evidence(run, 'adapter.py', 'synthetic fixture only')
        plan['inference_model'] = evidence(run, 'weights.pth', 'synthetic weights only')
        (run / 'method_plan.frozen.json').unlink()
        route_fixture(run, plan)
        evidence(run, 'plan.json', plan)
        frozen = gate.freeze(run, run / 'plan.json', registry)
        self.memory.export(self.sid, [0,0,100,100], [.5,.5], run / 'memory')
        out = run / 'out'; out.mkdir()
        result = evidence(run, 'out/result.json', {'score':0.6})
        worker = dict(**trial_fixture(),
            source_digest=self.sid, method_gate={'plan_sha256':frozen['plan_sha256']},
            adapter_sha256=plan['inference_adapter']['sha256'],
            inference_model_sha256=plan['inference_model']['sha256'],
            input_receipt={'path':'memory/receipt.json','sha256':gate.filehash(run/'memory/receipt.json')},
            memory_receipt_sha256=gate.filehash(run/'memory/receipt.json'),
            output_files={'result.json':result['sha256']})
        return run, registry, result, worker

    def test_baseline_result_has_valid_provenance_without_evaluation(self):
        run, registry, result, worker = self.bound_fixture()
        ref = evidence(run, 'out/memory_worker.json', worker)
        (run/'method_evaluation.json').unlink()
        self.assertEqual(verify_result(run,result,ref,registry)['status'],'INFERENCE_BOUND')

    def test_new_trials_reject_old_or_incomplete_isolation_evidence(self):
        run, registry, result, worker = self.bound_fixture()
        for changes in (
            {'isolation': 'landlock+seccomp'}, {'uid': 0}, {'gid': 0},
            {'trial_id': 'reused'}, {'worker_image': 'latest'},
            {'read_only_inputs': False}, {'network_access': True},
        ):
            with self.subTest(changes=changes):
                ref = evidence(run, 'out/memory_worker.json', {**worker, **changes})
                with self.assertRaises(gate.GateError):
                    verify_result(run, result, ref, registry)

    def test_modified_score_or_inference_binding_is_rejected(self):
        run, registry, result, worker = self.bound_fixture()
        for key, value in [('completed',False), ('source_digest','other'),
                           ('adapter_sha256','other'), ('inference_model_sha256','other'),
                           ('output_files',{}), ('memory_receipt_sha256','other')]:
            altered = dict(worker); altered[key] = value
            ref = evidence(run, 'out/memory_worker.json', altered)
            with self.subTest(key=key), self.assertRaises(gate.GateError):
                verify_result(run,result,ref,registry)
        ref = evidence(run, 'out/memory_worker.json', worker)
        changed = evidence(run, 'out/result.json', {'score':0.9})
        with self.assertRaisesRegex(gate.GateError,'changed after inference'):
            verify_result(run,changed,ref,registry)

    def test_manual_report_cannot_piggyback_on_bound_result(self):
        from pathology_method_gate import verify_manifest_result
        run, registry, result, worker = self.bound_fixture()
        evidence(run, 'out/memory_worker.json', worker)
        evidence(run, 'out/report.json', {'best':'manually chosen'})
        manifest={'artifacts':{'result':'out/result.json','memory_worker':'out/memory_worker.json',
                              'prediction':'out/result.json','overlay':'out/result.json','report':'out/report.json'}}
        with patch('pathology_method_gate.verify_result',return_value={'status':'INFERENCE_BOUND'}):
            errors=[]
            verify_manifest_result(run,manifest,errors)
        self.assertTrue(any('unchanged model-worker product: report' in e for e in errors))

    def test_manifest_rejects_manual_result(self):
        from pathology_intake import verify_run
        run = self.root / 'manual'; run.mkdir()
        evidence(run, 'pathology_manifest.json', {'artifacts':{'result':'result.json'}})
        evidence(run, 'result.json', {'status':'exploratory_unvalidated','score':0.9})
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(verify_run(run), 1)

    def test_region_overlay_endpoint_selects_the_verified_workflow_output(self):
        run = self.store.root / 'runs' / 'region_overlay'
        run.mkdir(parents=True)
        evidence(run, 'case_status.json', {'slide_id': self.sid})
        evidence(run, 'pathology_manifest.json', {'artifacts': {'overlay': 'worker-overlay.png'}})
        (run / 'worker-overlay.png').write_bytes(b'legacy worker overlay')
        for arm, record in (('model-only', 'region_proposal_plain.json'),
                            ('full-harness', 'region_proposal_full.json')):
            path = run / f'{arm}-overlay.png'
            path.write_bytes(arm.encode())
            evidence(run, record, {'overlay': {'path': path.name, 'sha256': gate.filehash(path)}})

        with patch('analysis_status.verified', return_value=True):
            for workflow, filename in (('model_only', 'model-only-overlay.png'),
                                       ('full_harness', 'full-harness-overlay.png')):
                query = 'Return the mask overlay'
                intake = evidence(run, 'request.json', {
                    'schema_version': 1, 'query': query, 'source_digest': self.sid,
                    'source_kind': 'virtual_slide', 'task_type': 'assessment', 'workflow': workflow,
                })
                plan = {'query': query, 'source_digest': self.sid, 'task_intake': intake,
                        'region_proposal': {'visualization': 'mask_overlay'}}
                evidence(run, 'method_plan.frozen.json', {'plan': plan})
                self.assertEqual(result_file(self.store, self.sid, run.name, 'overlay'), run / filename)

            del plan['region_proposal']['visualization']
            evidence(run, 'method_plan.frozen.json', {'plan': plan})
            self.assertEqual(result_file(self.store, self.sid, run.name, 'overlay'), run / 'worker-overlay.png')

    def test_verified_result_is_served_and_publishable_even_below_baseline(self):
        from pipeline import prepare, seal

        self.memory.move(self.sid, [500, 375])
        self.memory.capture(self.sid)
        prompt = self.store.freeze(self.sid, [0, 0, 100, 100], 'user')
        run = self.store.root / 'runs' / 'baseline'
        with patch('pipeline.mcp_server.call', return_value=[{'text': json.dumps(prompt)}]):
            with contextlib.redirect_stdout(io.StringIO()):
                prepare(self.store.root, run, 'structure', organ='fixture', stain='fixture')
        source = gate.read(run / 'source_record.json')
        weights = evidence(run, 'weights.pt', 'synthetic weights')
        adapter = evidence(run, 'adapter.py', 'synthetic adapter')
        task = evidence(run, 'request.json', {
            'schema_version': 1, 'query': 'Test baseline', 'source_digest': self.sid,
            'source_kind': 'virtual_slide', 'task_type': 'assessment',
            'required_labels': ['fixture score'],
        })
        plan = {
            'schema_version': 1, 'task_family': 'synthetic_fixture', 'method_id': 'fixture',
            'query': 'Test baseline', 'source_digest': self.sid, 'task_intake': task,
            'purpose': 'baseline', 'method_kind': 'trained_endpoint',
            'recipe': evidence(run, 'recipe.json', {'method': 'fixture'}),
            'inference_model': weights, 'inference_adapter': adapter,
            'scale': {'capture_mpp': [.5, .5], 'model_mpp': [.5, .5], 'physical_context_um': [50, 50],
                      'validated_min_mpp': [.5, .5], 'validated_max_mpp': [.5, .5],
                      'evidence': evidence(run, 'scale.json', {'mpp': [.5, .5]})},
            'endpoints': [{'id': 'fixture', 'requested_finding': 'Fixture endpoint',
                           'supported': True, 'output_label': 'fixture score', 'validation_label': 'fixture',
                           'compatibility_evidence': evidence(run, 'labels.json', {'label': 'fixture score'})}],
            'evaluation': {'split_unit': 'patient', 'max_trials': 1, 'require_fresh_test': True,
                           'criteria': [{'endpoint': 'fixture', 'metric': 'delta_auc', 'operator': '>=',
                                         'threshold': 0, 'rationale': 'Match the reference method'}]},
        }
        evidence(run, 'plan.json', plan)
        registry = self.root / 'synthetic_registry.jsonl'
        registry.touch()
        registry_patch = patch.object(gate, 'DEFAULT_REGISTRY', registry)
        registry_patch.start()
        self.addCleanup(registry_patch.stop)
        route_fixture(run, plan)
        frozen = gate.freeze(run, run / 'plan.json', registry)
        checkpoint = {'path': weights['path'], 'sha256': weights['sha256'], 'verified': True}
        preflight = gate.read(run / 'preflight.json')
        preflight.update(case_state='READY', completed=True, checkpoint=checkpoint,
                         mcp={'live_ui_url': 'fixture', 'effective_url': 'fixture',
                              'reachable': True, 'selected_roi_available': True},
                         runtime={'documented_environment': 'fixture', 'executable': 'python',
                                  'version': 'fixture', 'imports_passed': True},
                         gpu={'status': 'ready', 'device': 'cpu', 'safe_to_run': True})
        preflight['source']['remote_input_digest_verified'] = True
        evidence(run, 'preflight.json', preflight)

        out = run / 'output'
        out.mkdir()
        inference = {'completed': True, 'model': 'GPFM', 'checkpoint': weights['path'],
                     'checkpoint_sha256': weights['sha256'], 'training_domain': 'fixture',
                     'actual_output_labels': ['fixture score']}
        result = evidence(run, 'output/result.json', {
            **inference, **{key: source[key] for key in
                            ('slide_sha256', 'prompt_id', 'native_roi_sha256', 'memory_receipt_sha256')},
            'preprocessing': {'native_mpp': [.5, .5], 'model_input_mpp': [.5, .5],
                              'analyzed_bounds_level0': source['bounds_level0'], 'method': 'fixture'},
            'score': .6,
        })
        shutil.copyfile(run / 'native_roi.png', out / 'overlay.png')
        worker = {
            **trial_fixture(),
            'source_digest': self.sid, 'method_gate': {'plan_sha256': frozen['plan_sha256']},
            'adapter_sha256': adapter['sha256'], 'inference_model_sha256': weights['sha256'],
            'input_receipt': {'path': 'memory/receipt.json', 'sha256': source['memory_receipt_sha256']},
            'memory_receipt_sha256': source['memory_receipt_sha256'],
            'output_files': {'result.json': result['sha256'], 'overlay.png': gate.filehash(out / 'overlay.png')},
        }
        evidence(run, 'output/memory_worker.json', worker)
        manifest = gate.read(run / 'pathology_manifest.json')
        manifest.update(method_plan_sha256=frozen['plan_sha256'], inference=inference, runtime={'verified': True})
        manifest['routing'].update(
            documents_read=sorted(required_documents(['structure'], virtual=True)), decision='available_model',
            requested_endpoints=['Fixture endpoint'], target_labels=['target'],
            actual_output_labels=['fixture score'], training_domain='fixture',
        )
        manifest['artifacts'].update(
            result=result['path'], prediction=result['path'], execution_record=result['path'],
            overlay='output/overlay.png', scale_matched_input='native_roi.png',
            memory_worker='output/memory_worker.json',
        )
        evidence(run, 'pathology_manifest.json', manifest)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(seal(run))

        base = f'/api/slides/{self.sid}/analysis'
        record = self.client.get(base).json['cases'][0]
        self.assertTrue(record['result_verified'])
        self.assertEqual(record['improvement']['status'], 'NOT_EVALUATED')
        self.assertTrue(record['improvement']['next_steps'])
        with self.client.get(record['result_url']) as response:
            self.assertEqual(response.json['score'], .6)
        evidence(run, 'publication_artifacts.json', {'result': result})
        destination = self.root / 'published.json'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gate.main(['publish', '--run-dir', str(run), '--artifact', 'result',
                                        '--destination', str(destination)]), 0)
        self.assertEqual(destination.read_bytes(), (run / result['path']).read_bytes())

        # Exercise the current read-only verifier through the server workspace
        # gateway even when the older browser and agent forwards are unavailable.
        from analysis_server import application
        from slide_records import SlideRecords
        from server_connection import ServerConnection
        from app import create_app
        service = ThreadingHTTPServer(('127.0.0.1', 0), application(SlideRecords(self.store.root), 'fixture'))
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        connection = ServerConnection(9, 9, service.server_port)
        connection._set_status('connected', 'fixture')
        try:
            proxy = create_app(self.root/'proxy', server_connection=connection, agent_port=18768).test_client()
            public = proxy.get('/server'+base)
            self.assertEqual(public.status_code, 200)
            verified = public.json['cases'][0]
            self.assertTrue(verified['result_verified'])
            self.assertEqual(proxy.get('/server'+verified['result_url']).json['score'], .6)
            agent = {'SERVER_PORT': '18768'}
            private = proxy.get('/server/api/agent/slides/'+self.sid+'/analysis', environ_overrides=agent)
            self.assertEqual(private.status_code, 200)
            self.assertTrue(private.json['cases'][0]['result_verified'])
            self.assertNotIn('result_url', private.json['cases'][0])
            self.assertEqual(proxy.get('/server'+verified['result_url'], environ_overrides=agent).status_code, 403)
        finally:
            connection.close()
            service.shutdown()
            thread.join()
            service.server_close()

        calibration = evidence(run, 'calibration.json', {
            'plan_sha256': frozen['plan_sha256'], 'selected_before_test': True,
            'selected_at': frozen['frozen_at'], 'trained_model_sha256': weights['sha256'],
            'thresholds': {'fixture': .5},
        })
        samples = [{'id': 'negative', 'patient': 'test-n', 'label': 0, 'score': .8},
                   {'id': 'positive', 'patient': 'test-p', 'label': 1, 'score': .2}]
        baseline = [{**row, 'score': 1 - row['score']} for row in samples]
        evidence(run, 'method_evaluation.json', {
            'plan_sha256': frozen['plan_sha256'], 'registry_head_at_freeze': frozen['registry_head'],
            'started_at': gate.now(), 'trials_used': 1, 'target_gt_used_for_tuning': False,
            'test_used_for_selection': False, 'prior_test_exposure': False,
            'patients': {'train': ['train'], 'calibration': ['calibration'], 'test': ['test-n', 'test-p']},
            'trained_model': weights, 'calibration_record': calibration,
            'endpoints': {'fixture': {
                'label': 'fixture', 'threshold': .5,
                'predictions': evidence(run, 'test_predictions.json', samples),
                'baseline_predictions': evidence(run, 'baseline_predictions.json', baseline),
            }},
        })
        record = self.client.get(base).json['cases'][0]
        self.assertTrue(record['result_verified'])
        assessment = record['improvement']
        self.assertEqual(assessment['status'], 'NEEDS_IMPROVEMENT')
        self.assertEqual(assessment['metrics']['fixture']['auc'], 0)
        self.assertEqual(assessment['metrics']['fixture']['baseline_auc'], 1)
        self.assertEqual(assessment['metrics']['fixture']['delta_auc'], -1)
        self.assertTrue(any('below the matched baseline' in note for note in assessment['limitations']))
        with self.client.get(record['result_url']) as response:
            self.assertEqual(response.json['score'], .6)
        below_baseline = self.root / 'published_below_baseline.json'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gate.main(['publish', '--run-dir', str(run), '--artifact', 'result',
                                        '--destination', str(below_baseline)]), 0)
        self.assertEqual(below_baseline.read_bytes(), destination.read_bytes())


if __name__ == '__main__':
    unittest.main()
