"""Synthetic evidence fixtures: no specimen inference or model validity claims."""
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pathology_harness'/'scripts'))
from skills import required_documents
from pathology_intake import new_manifest, verify_run
from pathology_setup import new_preflight
from pathology_virtual import sha256


def fixture(run):
    run.mkdir(parents=True)
    manifest=new_manifest(run)
    # This fixture exercises retained pre-memory evidence, not a newly created run.
    manifest['created_at']='2026-11-11T00:00:00+00:00'
    for key in manifest['artifacts']:
        manifest['artifacts'][key]=key+'.txt' if key!='preflight' else 'preflight.json'
        (run/manifest['artifacts'][key]).write_text('synthetic '+key)
    for key,name in {'source_record':'source_record.json','prompt':'prompt.json',
                     'prompt_image':'prompt.jpg','execution_record':'execution.json'}.items():
        manifest['artifacts'][key]=name
    (run/'prompt.jpg').write_bytes(b'synthetic display')
    source=dict(source_kind='virtual_slide',slide_id='a'*64,slide_sha256='a'*64,
                prompt_id='b'*32,prompt_image_sha256=sha256(run/'prompt.jpg'),
                native_roi_sha256=sha256(run/'source_asset.txt'),bounds_level0=[10,20,30,40],
                slide_dimensions=[100,100],native_mpp=[.25,.25],scale_provenance='synthetic source',
                retained_source_uri='virtual-slide:sha256:'+'a'*64,color_policy='test',
                source_integrity_verified=True,pyramid_readable=True)
    (run/'source_record.json').write_text(json.dumps(source))
    (run/'prompt.json').write_text(json.dumps(dict(id=source['prompt_id'],slide_id=source['slide_id'],
        bounds_level0=source['bounds_level0'],image_sha256=source['prompt_image_sha256'],
        actor='user',selection_cleared=False)))
    manifest['routing']=dict(documents_read=sorted(required_documents(['structure'], virtual=True)),task_scale='structure',
        analysis_scope='roi',decision='direct_transfer',compatible=True,target_labels=['fixture'],
        actual_output_labels=['fixture'],training_domain='synthetic',validation_domain='synthetic',
        compatibility_rationale='test only',limitations='synthetic fixture, not specimen analysis')
    manifest['acquisition_qc']=dict(source_kind='virtual_slide',required=False)
    manifest['specimen_metadata']=dict(organ='synthetic organ',stain='synthetic stain')
    manifest['quality_checks']={'overlay_qc_passed':True}
    manifest['runtime']['verified']=True
    manifest['inference']=dict(completed=True,model='fixture-model',checkpoint='test/checkpoint.pt',
        checkpoint_sha256='c'*64,training_domain='synthetic',actual_output_labels=['fixture'])
    execution={**manifest['inference'],**{k:source[k] for k in ('prompt_id','slide_sha256','native_roi_sha256')},
        'preprocessing':dict(native_mpp=source['native_mpp'],model_input_mpp=[.5,.5],
                             analyzed_bounds_level0=source['bounds_level0'],method='synthetic fixture')}
    (run/'execution.json').write_text(json.dumps(execution))
    manifest['overlay_review']=dict(reviewer='test reviewer',reviewed_at='fixture-time',
        notes='test only',passed=True,overlay_sha256=sha256(run/'overlay.txt'))
    preflight=new_preflight(run)
    preflight.update(case_state='READY',completed=True,source_kind='virtual_slide',
        source={**{k:source[k] for k in ('prompt_id','slide_sha256','native_roi_sha256')},
                'native_roi_exported':True,'remote_input_digest_verified':True})
    preflight['mcp']=dict(live_ui_url='http://127.0.0.1:8767',effective_url='http://127.0.0.1:8767',
                          reachable=True,selected_roi_available=True)
    preflight['runtime']=dict(documented_environment='fixture',executable='python',version='fixture',imports_passed=True)
    preflight['checkpoint']=dict(path='test/checkpoint.pt',sha256='c'*64,verified=True)
    preflight['gpu']=dict(status='ready',device='fixture',safe_to_run=True)
    preflight['recovery']=dict(attempts=[],next_action='fixture review')
    (run/'preflight.json').write_text(json.dumps(preflight))
    save(run,manifest)
    return manifest


def save(run,manifest,rehash=True):
    if rehash:manifest['artifact_sha256']={k:sha256(run/v) for k,v in manifest['artifacts'].items() if v and (run/v).is_file()}
    (run/'pathology_manifest.json').write_text(json.dumps(manifest))


class VirtualGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.run=Path(self.tmp.name)/'fixture'
        self.manifest=fixture(self.run)

    def tearDown(self):self.tmp.cleanup()

    def verify(self):
        out=io.StringIO()
        # These legacy fixtures isolate provenance rules. Worker/result binding
        # is exercised by the Linux integration and result-gate tests.
        with patch('pathology_intake.verify_method'),patch('pathology_intake.verify_manifest_result'),contextlib.redirect_stdout(out),contextlib.redirect_stderr(out):result=verify_run(self.run)
        return result,out.getvalue()

    def test_legacy_fixture_cannot_publish_without_worker_receipt(self):
        out=io.StringIO()
        with patch('pathology_intake.verify_method'),contextlib.redirect_stdout(out),contextlib.redirect_stderr(out):
            result=verify_run(self.run)
        self.assertEqual(result,1,out.getvalue())
        self.assertIn('Missing result artifact: memory_worker',out.getvalue())

    def rejected(self,text):
        result,out=self.verify();self.assertEqual(result,1,out);self.assertIn(text,out)

    def test_complete_virtual_fixture_passes(self):
        result,out=self.verify();self.assertEqual(result,0,out)

    def test_virtual_nuclear_task_needs_no_human_qc_or_objective(self):
        self.manifest['routing'].update(task_scale='nuclear', documents_read=sorted(required_documents(['nuclear'], virtual=True)))
        save(self.run,self.manifest)
        self.assertEqual(self.verify()[0],0)

    def test_virtual_requires_organ_and_stain_only(self):
        for key in ('organ','stain'):
            with self.subTest(key=key):
                metadata=self.manifest['specimen_metadata'].copy()
                self.manifest['specimen_metadata'].pop(key)
                save(self.run,self.manifest);self.rejected('specimen_metadata.'+key)
                self.manifest['specimen_metadata']=metadata

    def test_legacy_virtual_acquisition_flags_are_not_gates(self):
        self.manifest['quality_checks'].update(focus_passed=False,coverage_passed=False)
        self.manifest['acquisition_qc']['human_review']={'suitable_task_scales':None,'focus_passed':False}
        save(self.run,self.manifest)
        self.assertEqual(self.verify()[0],0)

    def test_new_run_cannot_use_legacy_source_access(self):
        self.manifest['created_at']='2026-11-12T12:00:00+00:00'
        save(self.run,self.manifest);self.rejected('require schema 6')
        self.manifest['schema_version']=6
        save(self.run,self.manifest);self.rejected('Agent Memory verification failed')

    def test_agent_inspection_prompt_is_a_valid_virtual_source(self):
        p=json.loads((self.run/'prompt.json').read_text());p['actor']='agent'
        (self.run/'prompt.json').write_text(json.dumps(p));save(self.run,self.manifest)
        self.assertEqual(self.verify()[0],0)

    def test_missing_model_route_and_unsupported_labels_are_distinct(self):
        self.manifest['routing'].update(compatible=False,target_labels=['untrained'])
        save(self.run,self.manifest);self.assertEqual(self.verify()[0],0)

    def test_native_tamper_rejected_even_if_artifact_hashes_resealed(self):
        (self.run/'source_asset.txt').write_text('modified');save(self.run,self.manifest)
        self.rejected('Native ROI digest does not match')

    def test_prompt_and_preflight_binding(self):
        preflight=json.loads((self.run/'preflight.json').read_text());preflight['source']['prompt_id']='d'*32
        (self.run/'preflight.json').write_text(json.dumps(preflight));save(self.run,self.manifest)
        self.rejected('Preflight is not bound')

    def test_physical_profile_cannot_hide_virtual_source(self):
        self.manifest['acquisition_qc']['source_kind']='field';save(self.run,self.manifest)
        self.rejected('cannot be reported under physical acquisition QC')

    def test_wsi_claim_needs_more_than_navigation(self):
        self.manifest['routing']['analysis_scope']='wsi';save(self.run,self.manifest)
        self.rejected('retained model coverage_record')

    def test_unknown_scale_and_unreviewed_overlay(self):
        record=json.loads((self.run/'source_record.json').read_text());record['native_mpp']=[None,None]
        (self.run/'source_record.json').write_text(json.dumps(record))
        self.manifest['overlay_review']['passed']=False;save(self.run,self.manifest)
        self.rejected('two verified positive scales')

    def test_execution_scale_crop_and_checkpoint_match(self):
        record=json.loads((self.run/'execution.json').read_text())
        record['preprocessing']['analyzed_bounds_level0']=[10,20,10,10]
        record['checkpoint_sha256']='d'*64
        (self.run/'execution.json').write_text(json.dumps(record));save(self.run,self.manifest)
        self.rejected('Execution must cover the retained ROI');self.rejected('Execution record inference mismatch')

    def test_malformed_qc_fails_without_crashing(self):
        for qc in (None,{'source_kind':'invalid'}):
            with self.subTest(qc=qc):
                self.manifest['acquisition_qc']=qc;save(self.run,self.manifest)
                self.assertEqual(self.verify()[0],1)

    def test_adaptation_without_validation_can_report_verified_outputs(self):
        self.manifest['routing']['decision']='validated_adaptation';save(self.run,self.manifest)
        self.assertEqual(self.verify()[0],0)


if __name__=='__main__':unittest.main()
