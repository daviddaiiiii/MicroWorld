import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from app import create_app


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        source=self.root/'fixture.png'
        im=Image.new('RGB',(600,400),'white')
        for x in range(200,400):
            for y in range(100,300):im.putpixel((x,y),(220,20,30))
        im.save(source)
        self.app=create_app(self.root/'data');self.store=self.app.store
        self.meta=self.store.ingest(source);self.sid=self.meta['id'];self.store.activate(self.sid)
        self.client=self.app.test_client();self.headers={'X-OpenMHS-Client':'virtual-viewer'}

    def tearDown(self):
        for s,_ in self.store.handles.values():s.close()
        self.temp.cleanup()

    def post(self,path,data):
        return self.client.post(path,json=data,headers=self.headers)

    def test_region_pixels_and_scale(self):
        raw,info=self.store.region(self.sid,[200,100,200,200],100)
        image=Image.open(io.BytesIO(raw))
        self.assertEqual(image.size,(100,100));self.assertLess(image.getpixel((50,50))[1],30)
        self.assertEqual(info['effective_mpp'],[None,None])
        for bounds in ([-1,0,10,10],[0,0,601,20],[0,0,float('nan'),10],[0,0,True,10],[0,0,0,2]):
            with self.assertRaises(ValueError):self.store.region(self.sid,bounds)
        with self.assertRaises(ValueError):self.store.region(self.sid,[0,0,20,20],999999)

    def test_user_agent_independent_and_tombstone(self):
        first=self.store.freeze(self.sid,[100,100,40,40])
        original=(self.store.root/'prompts'/first['id']/'roi.jpg').read_bytes()
        agent=self.store.freeze(self.sid,[200,200,30,30],'agent')
        self.assertNotEqual(first['id'],agent['id']);self.assertEqual(self.store.latest()['id'],first['id'])
        self.store.viewport(self.sid,'agent',[10,10,100,100])
        self.assertIsNone(self.store.viewport(self.sid,'user'))
        second=self.store.freeze(self.sid,[300,100,40,40])
        self.assertNotEqual(first['id'],second['id'])
        self.assertEqual(original,(self.store.root/'prompts'/first['id']/'roi.jpg').read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(),first['image_sha256'])
        self.store.freeze(self.sid,None);self.assertTrue(self.store.latest()['selection_cleared'])

    def test_slide_switch_has_no_stale_roi(self):
        self.store.freeze(self.sid,[100,100,40,40])
        other=self.root/'other.png';Image.new('RGB',(10,10),'black').save(other)
        sid=self.store.ingest(other)['id'];self.store.activate(sid)
        self.assertTrue(self.store.latest()['selection_cleared'])

    def test_dzi_and_tile(self):
        self.assertIn('Width="600"',self.store.dzi(self.sid))
        image=self.store.tile(self.sid,10,0,0)
        self.assertTrue(image.startswith(b'\xff\xd8'))
        self.assertEqual(image,self.store.tile(self.sid,10,0,0))
        self.assertLessEqual(self.store.cache_bytes,self.store.cache_limit)

    def test_mutated_source_rejected_even_with_cached_tiles(self):
        self.store.tile(self.sid,10,0,0)
        with Path(self.meta['source_file']).open('ab') as f:f.write(b'changed')
        with self.assertRaises(ValueError):self.store.tile(self.sid,10,0,0)

    def test_local_http_and_path_validation(self):
        path=f'/api/slides/{self.sid}/selection/user'
        self.assertEqual(self.client.post(path,json={'bounds':None}).status_code,403)
        self.assertEqual(self.client.post(path,json={'bounds':None},headers={**self.headers,'Origin':'https://other.example'}).status_code,403)
        self.assertEqual(self.client.get('/api/slides',headers={'Host':'evil.example'}).status_code,403)
        self.assertEqual(self.post(path,{'bounds':[-1,0,10,10]}).status_code,400)
        result=self.post(path,{'bounds':[10,10,20,20]});self.assertEqual(result.status_code,200)
        self.assertEqual(self.client.get('/api/prompts/latest').json['id'],result.json['id'])
        self.assertEqual(self.client.get('/api/slides/not-an-id').status_code,400)

    def test_cross_site_navigation_only_opens_viewer_document(self):
        navigation = {'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate',
                      'Sec-Fetch-Dest': 'document'}
        with self.client.get('/', headers=navigation) as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'MicroWorld', response.data)
        self.assertEqual(self.client.get('/api/slides', headers=navigation).status_code, 403)
        self.assertEqual(self.client.get(f'/api/slides/{self.sid}/overview.jpg', headers=navigation).status_code, 403)
        self.assertEqual(self.client.get('/', headers={**navigation, 'Sec-Fetch-Dest': 'iframe'}).status_code, 403)
        self.assertEqual(self.client.get('/', headers={**navigation, 'Origin': 'https://other.example'}).status_code, 403)
        self.assertEqual(self.client.post('/api/slides', headers={**navigation, **self.headers}).status_code, 403)
        self.assertEqual(self.client.get('/', headers=navigation,
                                        environ_overrides={'SERVER_PORT': '8771'}).status_code, 403)

    def test_custom_agent_port_only_exposes_restricted_routes(self):
        app = create_app(self.store.root, agent_port=18768)
        client = app.test_client()
        agent = {'SERVER_PORT': '18768'}
        with client.get('/') as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(client.get('/api/slides').status_code, 200)
        self.assertEqual(client.get('/', environ_overrides=agent).status_code, 403)
        self.assertEqual(client.get('/api/slides', environ_overrides=agent).status_code, 403)
        metadata = client.get('/api/agent/slides', environ_overrides=agent).json
        self.assertEqual(metadata['active_slide_id'], self.sid)
        self.assertNotIn('source_file', metadata['slides'][0])
        health = client.get('/api/health', environ_overrides=agent).json
        self.assertEqual(health['application'], 'microworld_virtual_viewer')
        self.assertFalse(health['hardware_control'])
        self.assertEqual(health['workspace_id'], hashlib.sha256(str(self.store.root).encode()).hexdigest())
        with client.get('/theme/microworld.css') as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'--mw-accent', response.data)

    def test_xml_retains_exclusion_groups(self):
        xml=self.root/'annotation.xml'
        xml.write_text('<ASAP_Annotations><Annotations><Annotation Name="A" PartOfGroup="Exclusion" Color="#ff0000"><Coordinates><Coordinate Order="2" X="12" Y="13"/><Coordinate Order="0" X="1" Y="2"/><Coordinate Order="1" X="3" Y="4"/></Coordinates></Annotation></Annotations></ASAP_Annotations>')
        layer=self.store.import_asap(self.sid,xml)
        self.assertEqual(layer['polygons'][0]['label'],'Exclusion')
        self.assertEqual(layer['polygons'][0]['points'][0],[1,2])
        self.store.import_asap(self.sid,xml)
        self.assertEqual(len(self.store.annotations(self.sid)['layers']),1)

    def test_upload_and_provenance(self):
        import time
        raw=io.BytesIO();Image.new('RGB',(50,40),'blue').save(raw,'PNG');raw.seek(0)
        result=self.client.post('/api/upload',data={'file':(raw,'sample.png'),'source_url':'https://example.org/source'},headers=self.headers)
        self.assertEqual(result.status_code,202)
        for _ in range(100):
            job=self.client.get('/api/jobs/'+result.json['job_id']).json
            if job['status']!='indexing':break
            time.sleep(.01)
        self.assertEqual(job['status'],'ready')
        self.assertEqual(self.store.meta(job['slide_id'])['provenance']['source_url'],'https://example.org/source')

    def test_server_reimport_after_rename_repairs_existing_slide(self):
        old = self.root/'old-name.png'
        Image.new('RGB',(50,40),'purple').save(old)
        original = {'import_method':'server_file_picker','server_relative_path':old.name}
        first = self.store.ingest(old,adopt=True,provenance=original)
        sid = first['id']
        self.store.dzi(sid)
        new = old.rename(self.root/'new-name.png')
        current = dict(original,server_relative_path=new.name)
        result = self.store.ingest(new,adopt=True,provenance=current)
        self.assertEqual((result['id'],result['name'],result['source_file']),(sid,new.name,str(new.resolve())))
        self.assertEqual(result['provenance'],original)
        self.assertEqual(result['last_server_selection'],current)
        self.assertIn('Width="50"',self.store.dzi(sid))


if __name__=='__main__':unittest.main()
