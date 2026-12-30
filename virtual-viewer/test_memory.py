"""Synthetic tests of observation boundaries, sampling, coverage and recovery."""
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from app import create_app
from memory import AgentMemory, uncovered
from store import write_json,read_json

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pathology_harness'/'scripts'))
from pathology_memory import verify_receipt,verify_bundle,verify_memory


class MemoryTests(unittest.TestCase):
    def test_slow_mosaics_leave_status_and_picker_responsive(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        self.memory.capture(self.sid)
        rendering = threading.Barrier(3)
        release = threading.Event()
        verify = self.memory.verify_capture

        def slow_verify(session, record):
            rendering.wait(timeout=5)
            release.wait(timeout=5)
            return verify(session, record)

        path = f'/api/agent/slides/{self.sid}/mosaic.jpg'
        with patch.object(self.memory,'verify_capture',side_effect=slow_verify), ThreadPoolExecutor(2) as pool:
            previews = [pool.submit(self.app.test_client().get,path) for _ in range(2)]
            try:
                rendering.wait(timeout=5)
                self.assertEqual(self.client.get(path).status_code,503)
                self.assertEqual(self.memory.status(self.sid)['capture_count'],1)
                with patch.dict(self.app.config,{'VIRTUAL_SERVER_MODE':True,'VIRTUAL_SERVER_SETTINGS':{'storage_path':str(self.root),'additional_storage_roots':[]}}):
                    self.assertEqual(self.client.get('/api/server-files').status_code,200)
            finally:
                release.set()
            self.assertTrue(all(f.result().status_code==200 for f in previews))

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        source=self.root/'fixture.png'
        im=Image.new('RGB',(2400,1800),'white')
        im.paste((50,120,180),(0,0,1200,900));im.paste((190,40,70),(1200,900,2400,1800));im.save(source)
        self.app=create_app(self.root/'data');self.store=self.app.store;self.memory=self.app.memory
        self.sid=self.store.ingest(source)['id'];self.store.activate(self.sid)
        self.memory.configure(self.sid,mpp=[.5,.5],provenance='Synthetic test calibration')
        self.client=self.app.test_client();self.headers={'X-OpenMHS-Client':'virtual-viewer'}

    def tearDown(self):
        session=self.memory.session(self.sid)
        if session.get('job'):self.memory.control(self.sid,'cancel')
        for worker in list(self.memory.workers.values()):worker.join(3)
        for slide,_ in self.store.handles.values():slide.close()
        self.temp.cleanup()

    def finish(self):
        for worker in list(self.memory.workers.values()):worker.join(15)
        state=self.memory.status(self.sid)
        self.assertEqual(state['job']['state'],'completed',state['job'])
        return state

    def test_profile_and_no_upsampling(self):
        for objective,fov in [(2.5,[1200.,900.]),(5,[1200.,900.]),(10,[1200.,900.]),
                              (20,[1000.,750.]),(40,[500.,375.]),(60,[333.5,250.])]:
            state=self.memory.configure(self.sid,objective=objective)
            self.assertEqual(state['fov_um'],fov)
            self.assertTrue(all(v>=.5 for v in state['effective_mpp']))
        self.memory.configure(self.sid,objective=2.5)
        self.assertEqual(self.memory.status(self.sid)['requested_mpp'],[4.,4.])
        with self.assertRaises(ValueError):self.memory.configure(self.sid,objective=80)

    def test_unseen_denied_and_move_is_geometry_only(self):
        with self.assertRaises(PermissionError):self.memory.compose(self.sid,[0,0,20,20],[.5,.5])
        self.memory.move(self.sid,[500,375])
        self.assertEqual(self.memory.status(self.sid)['capture_count'],0)
        with self.assertRaises(PermissionError):self.memory.compose(self.sid,[0,0,20,20],[.5,.5])
        cap=self.memory.capture(self.sid)
        im,receipt=self.memory.compose(self.sid,[0,0,100,100],[.5,.5])
        self.assertEqual(im.getpixel((50,50)),(50,120,180))
        self.assertEqual(receipt['captures'][0]['id'],cap['id'])
        self.assertEqual(self.memory.capture(self.sid)['id'],cap['id'])

    def test_gaps_and_coarse_capture_denied(self):
        self.assertTrue(uncovered([0,0,100,100],[[0,0,49,100],[50,0,50,100]]))
        self.memory.configure(self.sid,objective=20)
        self.memory.capture(self.sid)
        with self.assertRaises(PermissionError):self.memory.compose(self.sid,[300,300,10,10],[.25,.25])
        with self.assertRaises(ValueError):self.memory.plan(self.sid,'wsi',required_mpp=[.25,.25],reason='test')

    def test_coarse_capture_can_be_previewed_without_inventing_detail(self):
        self.memory.configure(self.sid,objective=20,mpp=[.25,.25],provenance='Synthetic native sampling')
        self.memory.capture(self.sid)
        im,receipt=self.memory.preview(self.sid,[100,100,40,40])
        self.assertEqual(im.size,(20,20));self.assertEqual(receipt['output_mpp'],[.5,.5])
        with self.assertRaises(PermissionError):self.memory.compose(self.sid,[100,100,40,40],[.25,.25])
        result=self.client.post(f'/api/agent/slides/{self.sid}/selection',json={'bounds':[100,100,40,40]},headers=self.headers)
        self.assertEqual(result.status_code,200,result.json)

    def test_rejects_retired_tissue_task(self):
        with self.assertRaisesRegex(ValueError, 'Unknown task scale'):
            self.memory.plan(self.sid, 'tissue', reason='Synthetic test')

    def test_scan_full_coverage_and_resume(self):
        self.store.freeze(self.sid,[20,20,50,50]);before=self.store.latest()
        self.memory.plan(self.sid,'wsi',interval=.1,reason='Whole-slide synthetic coverage')
        self.memory.control(self.sid,'start')
        time.sleep(.25);self.memory.control(self.sid,'pause')
        for worker in list(self.memory.workers.values()):worker.join(3)
        paused=self.memory.status(self.sid);self.assertEqual(paused['job']['state'],'paused')
        self.memory.control(self.sid,'resume');state=self.finish()
        self.assertEqual(state['coverage_fraction'],1)
        self.assertEqual(self.store.latest(),before)
        self.assertIsNone(self.store.viewport(self.sid,'user'))

    def test_persistent_memory_and_restart_detection(self):
        self.memory.capture(self.sid)
        fresh=AgentMemory(self.store)
        self.assertEqual(fresh.status(self.sid)['capture_count'],1)
        self.memory.plan(self.sid,'nuclear',bounds=[0,0,100,100],reason='test')
        session=self.memory.session(self.sid);session['job']['state']='running';self.memory.save(session,'fixture')
        self.assertEqual(fresh.status(self.sid)['job']['state'],'paused')
        session=fresh.session(self.sid);session['job']['state']='failed';fresh.save(session,'fixture')
        with self.assertRaises(ValueError):fresh.configure(self.sid,objective=20)

    def test_clear_starts_fresh_memory_without_changing_user_selection(self):
        self.store.freeze(self.sid,[20,20,100,100]);selection=self.store.latest()
        first=self.memory.capture(self.sid)
        cleared=self.memory.clear(self.sid)
        self.assertEqual(cleared['capture_count'],0)
        self.assertEqual(cleared['cleared_capture_count'],1)
        self.assertNotEqual(cleared['id'],first['session_id'])
        self.assertEqual(self.store.latest(),selection)
        self.assertTrue((self.memory.root/self.sid/first['session_id']/'captures'/(first['id']+'.png')).is_file())
        self.assertEqual(self.client.post(f'/api/agent/slides/{self.sid}/memory/clear',headers=self.headers).status_code,200)

    def test_export_reconstruction_and_tamper(self):
        cap=self.memory.capture(self.sid);bounds=cap['bounds_level0'];export=self.root/'export'
        self.memory.export(self.sid,bounds,[.5,.5],export)
        verify_receipt(export/'receipt.json',self.sid)
        im=Image.open(export/'input.png');im.putpixel((0,0),(0,0,0));im.save(export/'input.png')
        from store import digest
        receipt=read_json(export/'receipt.json');receipt['input_sha256']=digest(export/'input.png');write_json(export/'receipt.json',receipt)
        with self.assertRaisesRegex(ValueError,'not derived'):verify_receipt(export/'receipt.json',self.sid)

    def test_low_objective_export_reconstructs_at_captured_sampling(self):
        for objective in (2.5, 5, 10):
            with self.subTest(objective=objective):
                self.memory.clear(self.sid)
                self.memory.configure(self.sid, objective=objective)
                field = self.memory.capture(self.sid)
                export = self.root / f'export-{objective}'
                receipt = self.memory.export(self.sid, field['bounds_level0'],
                                             field['effective_mpp'], export)
                verified = verify_receipt(export / 'receipt.json', self.sid)
                self.assertEqual(verified['input_sha256'], receipt['input_sha256'])
                self.assertEqual(verified['captures'][0]['objective'], objective)

    def test_gateway_rejects_originals_annotations_and_paths(self):
        for path in ['/','/api/slides',f'/api/slides/{self.sid}/overview.jpg',f'/api/slides/{self.sid}/slide.dzi',f'/api/slides/{self.sid}/annotations']:
            response=self.client.get(path,environ_overrides={'SERVER_PORT':'8771'})
            self.assertEqual(response.status_code,403,path)
        response=self.client.get('/api/agent/slides',environ_overrides={'SERVER_PORT':'8771'})
        self.assertEqual(response.status_code,200)
        self.assertNotIn('source_file',response.json['slides'][0])
        self.store.freeze(self.sid,[0,0,120,100])
        response=self.client.get('/api/agent/prompts/latest',environ_overrides={'SERVER_PORT':'8771'})
        self.assertNotIn('image_sha256',response.json)
        response=self.client.post(f'/api/agent/slides/{self.sid}/region',json={'bounds':[0,0,20,20]},headers=self.headers)
        self.assertEqual(response.status_code,403)

    def test_seed_and_edge_clipping(self):
        a=self.memory.move(self.sid,seed=37);b=self.memory.move(self.sid,seed=37)
        self.assertEqual(a['bounds_level0'],b['bounds_level0'])
        for center in [[0,0],[2400,1800]]:
            state=self.memory.move(self.sid,center);x,y,w,h=state['bounds_level0']
            self.assertGreaterEqual(x,0);self.assertLessEqual(x+w,2400);self.assertLessEqual(y+h,1800)

    def test_no_hidden_source_reads_on_memory_retrieval(self):
        cap=self.memory.capture(self.sid)
        with patch.object(self.store,'handle',side_effect=AssertionError('Original access forbidden')):
            self.memory.compose(self.sid,cap['bounds_level0'],[.5,.5])
            for mode in ('slide','area','all'): self.memory.mosaic(self.sid,fit=mode)

    def test_memory_fit_keeps_local_area_large_and_unseen_gaps_blank(self):
        self.memory.move(self.sid,[500,375]);self.memory.capture(self.sid)
        self.memory.move(self.sid,[1900,1425]);latest=self.memory.capture(self.sid)
        with patch.object(self.store,'handle',side_effect=AssertionError('Original access forbidden')):
            local=self.memory.mosaic(self.sid,fit='area')
            self.assertEqual(local.info['memory_view']['bounds_level0'],latest['bounds_level0'])
            self.assertEqual(local.info['memory_view']['capture_count'],1)
            self.assertEqual(local.size,(800,600))
            self.assertEqual(local.getpixel((400,300)),(190,40,70))
            all_fields=self.memory.mosaic(self.sid,fit='all')
            self.assertEqual(all_fields.info['memory_view']['capture_count'],2)
            self.assertEqual(all_fields.getpixel((400,300)),(230,232,228))
            full=self.memory.mosaic(self.sid)
            self.assertEqual(full.info['memory_view']['bounds_level0'],[0,0,2400,1800])
        # A newly captured bridge connects both groups; no cached local crop
        # may hide an earlier field after the connected area changes.
        self.memory.move(self.sid,[1200,900]);self.memory.capture(self.sid)
        joined=self.memory.mosaic(self.sid,fit='area')
        self.assertEqual(joined.info['memory_view']['capture_count'],3)
        self.assertEqual(joined.info['memory_view']['bounds_level0'],[0,0,2400,1800])
        response=self.client.get(f'/api/agent/slides/{self.sid}/mosaic.jpg?fit=area',headers=self.headers)
        self.assertEqual(json.loads(response.headers['X-Memory-View']),joined.info['memory_view'])
        self.assertEqual(self.client.get(f'/api/agent/slides/{self.sid}/mosaic.jpg?fit=unknown',headers=self.headers).status_code,400)

    def test_tiled_export_and_missing_tile_denial(self):
        cap=self.memory.capture(self.sid);destination=self.root/'bag'
        with patch.object(self.store,'handle',side_effect=AssertionError('Original access forbidden')):
            bag=self.memory.export_bag(self.sid,cap['bounds_level0'],[.5,.5],destination,256)
        verify_bundle(destination/'receipt.json',self.sid)
        self.assertGreater(len(bag['tiles']),1)
        bag['tiles'].pop();write_json(destination/'receipt.json',bag)
        with self.assertRaisesRegex(ValueError,'gaps'):verify_bundle(destination/'receipt.json',self.sid)

    def test_gate_requires_bound_worker_and_resolution(self):
        from store import digest
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
        from test_pathology_method_gate import trial_fixture
        cap=self.memory.capture(self.sid);folder=self.root/'memory'
        receipt=self.memory.export(self.sid,cap['bounds_level0'],[.5,.5],folder)
        source={'memory_receipt_sha256':digest(folder/'receipt.json'),'slide_sha256':self.sid,
                'memory_session_id':receipt['session_id'],'bounds_level0':cap['bounds_level0'],
                'native_roi_sha256':receipt['input_sha256']}
        manifest={'harness_revision':2,'artifacts':{'memory_receipt':'memory/receipt.json','memory_worker':'worker.json'}}
        execution={'memory_receipt_sha256':source['memory_receipt_sha256'],'preprocessing':{'model_input_mpp':[.5,.5]}}
        write_json(self.root/'worker.json',{**trial_fixture(), 'memory_receipt_sha256':source['memory_receipt_sha256']})
        self.assertEqual(verify_memory(self.root,manifest,source,execution),[])
        execution['preprocessing']['model_input_mpp']=[.25,.25]
        self.assertIn('finer pixels',str(verify_memory(self.root,manifest,source,execution)))
        execution['preprocessing']['model_input_mpp']=[.5,.5]
        (self.root/'worker.json').unlink()
        self.assertTrue(verify_memory(self.root,manifest,source,execution))


if __name__=='__main__':unittest.main()
