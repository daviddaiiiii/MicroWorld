"""Transport and source tests use generated color images and mocked remote I/O."""
import base64
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from app import create_app
from store import digest, read_json, write_json
from pipeline import prepare, stage, set_metadata
from collect import collect


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        source=self.root/'fixture.png';Image.new('RGB',(100,80),(12,34,56)).save(source)
        self.app=create_app(self.root/'data');self.store=self.app.store
        meta=self.store.ingest(source);self.sid=meta['id'];self.store.activate(self.sid)
        # Explicit synthetic calibration for export/gate integration tests only.
        meta['mpp']=[.25,.25];write_json(self.store.slide_dir(self.sid)/'manifest.json',meta)
        self.prompt=self.store.freeze(self.sid,[10,20,30,40])
        self.run=self.store.root/'runs/fixture_case'

    def tearDown(self):
        for slide,_ in self.store.handles.values():slide.close()
        self.temp.cleanup()

    def prepare(self,organ='fixture organ',stain='fixture stain',prompt_id=None):
        self.app.memory.capture(self.sid)
        p=self.prompt
        with patch('pipeline.mcp_server.call',return_value=[{'text':json.dumps(p)}]),contextlib.redirect_stdout(io.StringIO()):
            return prepare(self.store.root,self.run,'structure',organ=organ,stain=stain,prompt_id=prompt_id)

    def test_native_export_requires_no_acquisition_qc(self):
        result=self.prepare();self.assertEqual(result['metadata_errors'],[])
        self.assertEqual(result['case_state'],'ACTIVE')
        with Image.open(self.run/'native_roi.png') as image:
            self.assertEqual(image.size,(30,40));self.assertEqual(image.getpixel((0,0)),(12,34,56))
        self.assertEqual(self.store.latest()['id'],self.prompt['id'])
        source=read_json(self.run/'source_record.json')
        self.assertEqual(source['native_roi_sha256'],digest(self.run/'native_roi.png'))
        self.assertFalse(read_json(self.run/'pathology_manifest.json')['inference']['completed'])
        with self.assertRaisesRegex(ValueError,'already exists'):self.prepare()

    def test_missing_metadata_waits_only_for_organ_and_stain(self):
        result=self.prepare(organ=None,stain=None)
        self.assertEqual(result['case_state'],'WAITING_USER')
        self.assertEqual(len(result['metadata_errors']),2)
        manifest=read_json(self.run/'pathology_manifest.json')
        self.assertNotIn('focus_passed',manifest['quality_checks'])
        self.assertNotIn('human_review',manifest['acquisition_qc'])
        result=set_metadata(self.run,organ='fixture organ',stain='fixture stain')
        self.assertEqual(result['case_state'],'ACTIVE')
        self.assertEqual(result['metadata_errors'],[])
        manifest=read_json(self.run/'pathology_manifest.json')
        manifest['routing'].update(compatible=True,decision='direct_transfer')
        write_json(self.run/'pathology_manifest.json',manifest)
        set_metadata(self.run,organ='different fixture organ')
        self.assertFalse(read_json(self.run/'pathology_manifest.json')['routing']['compatible'])

    def test_user_recorded_mpp_is_retained_with_explicit_provenance(self):
        meta=self.store.meta(self.sid);meta['mpp']=[None,None]
        write_json(self.store.slide_dir(self.sid)/'manifest.json',meta)
        self.app.memory.configure(self.sid,mpp=[.25,.25],provenance='User-reported approximate MPP; image metadata absent.')
        self.app.memory.capture(self.sid)
        p=self.prompt
        with patch('pipeline.mcp_server.call',return_value=[{'text':json.dumps(p)}]),contextlib.redirect_stdout(io.StringIO()):
            prepare(self.store.root,self.run,'nuclear',organ='fixture organ',stain='H&E',
                    mpp=[.25,.25],mpp_provenance='User-reported approximate MPP; image metadata absent.')
        source=read_json(self.run/'source_record.json')
        self.assertEqual(source['native_mpp'],[.25,.25])
        self.assertEqual(source['scale_provenance'],'User-reported approximate MPP; image metadata absent.')

    def test_agent_region_can_be_prepared_without_a_new_user_handoff(self):
        candidate=self.store.freeze(self.sid,[40,30,30,20],'agent')
        self.prepare(prompt_id=candidate['id'])
        self.assertEqual(read_json(self.run/'source_record.json')['request_prompt_id'],candidate['id'])
        self.assertEqual(self.store.latest()['id'],self.prompt['id'])

    def test_transfer_mismatch_does_not_mark_input_verified(self):
        self.prepare()
        # This exercises the bounded remote-transfer branch; server-local
        # staging has a distinct zero-transfer contract.
        with patch('pipeline.SERVER_MODE',False),patch('pipeline.Remote') as remote:
            remote.return_value.execute.return_value=json.dumps({'run_id':self.run.name,'verified_artifacts':{}})
            with self.assertRaisesRegex(ValueError,'digest mismatch'):stage(self.run)
        self.assertFalse(read_json(self.run/'preflight.json')['source']['remote_input_digest_verified'])

    def test_blocked_route_cannot_collect_or_open_results(self):
        self.prepare()
        with patch('collect.Remote') as remote:
            with self.assertRaisesRegex(ValueError,'routing.decision'):collect(self.run)
            remote.assert_not_called()
        status=read_json(self.run/'case_status.json');status['result_verified']=True
        write_json(self.run/'case_status.json',status)
        client=self.app.test_client()
        data=client.get('/api/slides/'+self.sid+'/analysis').json
        self.assertTrue(data['cases'][0]['matches_current_selection'])
        self.assertFalse(data['cases'][0]['result_verified'])
        self.assertEqual(client.get('/api/slides/'+self.sid+'/analysis/'+self.run.name+'/overlay').status_code,400)
        self.store.freeze(self.sid,[20,20,20,20])
        data=client.get('/api/slides/'+self.sid+'/analysis').json
        self.assertFalse(data['cases'][0]['matches_current_selection'])

    def test_legacy_collection_keeps_overlay_review_as_pending(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tests'))
        from test_pathology_virtual import fixture
        manifest=fixture(self.run)
        result=read_json(self.run/'execution.json')
        files={}
        for key in ('scale_matched_input','prediction','overlay','result'):
            data=json.dumps(result).encode() if key=='result' else ('synthetic '+key).encode()
            name='result.json' if key=='result' else key+'.txt'
            import hashlib
            files[key]=dict(name=name,sha256=hashlib.sha256(data).hexdigest(),data=base64.b64encode(data).decode())
        # Mocked file payloads belong to the non-server collection branch.
        with patch('collect.SERVER_MODE',False),patch('collect.Remote') as remote:
            remote.return_value.execute.return_value=json.dumps(dict(result=result,files=files,checkpoint_verified=True))
            remote.return_value.redact.side_effect=lambda value:value
            response=collect(self.run)
        self.assertTrue(response['inference_completed']);self.assertNotIn('result_verified',response)
        manifest=read_json(self.run/'pathology_manifest.json')
        self.assertFalse(manifest['quality_checks']['overlay_qc_passed'])
        self.assertNotIn('overlay_review',manifest)
        self.assertFalse(read_json(self.run/'case_status.json')['result_verified'])


if __name__=='__main__':unittest.main()
