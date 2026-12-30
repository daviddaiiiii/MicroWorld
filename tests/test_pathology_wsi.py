"""Synthetic WSI provenance tests; no real specimen inference claims."""
import json
import math
import struct
import tempfile
import unittest
from pathlib import Path
import test_pathology_virtual as roi
fixture, save = roi.fixture, roi.save
from pathology_virtual import sha256


def wsi_fixture(run):
    m=fixture(run)
    def write(name,value):
        (run/name).write_text(json.dumps(value))
    s=json.loads((run/'source_record.json').read_text())
    s.update(input_profile='wsi_tile_bag',slide_sha256=sha256(run/'source_asset.txt'),
             bounds_level0=[0,0,100,100])
    s['slide_id']=s['slide_sha256'];s.pop('native_roi_sha256')
    header=repr({'descr':'<f2','fortran_order':False,'shape':(2,1024)}).encode()+b'\n'
    (run/'features.npy').write_bytes(b'\x93NUMPY\x01\x00'+struct.pack('<H',len(header))+header+struct.pack('<2048e',*([0]*2048)))
    s['model_input_sha256']=sha256(run/'features.npy');write('source_record.json',s)
    p=json.loads((run/'prompt.json').read_text());p.update(slide_id=s['slide_id'],bounds_level0=s['bounds_level0']);write('prompt.json',p)
    labels=['metastasis absent','metastasis present']
    m['routing'].update(task_scale='wsi',documents_read=sorted(roi.required_documents(['wsi'], virtual=True)),analysis_scope='wsi',target_labels=labels,actual_output_labels=labels)
    m['inference']['actual_output_labels']=labels
    m['inference']['encoder_sha256']='e'*64
    c={k:s[k] for k in ('slide_sha256','model_input_sha256','slide_dimensions')}
    c.update(tile_count=2,feature_shape=[2,1024],sampling_policy='synthetic',exclusions='synthetic',model_aggregation='max logits',
        tiles=[dict(tile=i,bounds_level0=[i*20,0,20,20],native_rgb_sha256='c'*64) for i in range(2)])
    write('coverage.json',c)
    e={**m['inference'],**{k:s[k] for k in ('prompt_id','slide_sha256','model_input_sha256')},
        'input_profile':'wsi_tile_bag','runner_sha256':'f'*64,'coverage_sha256':sha256(run/'coverage.json'),
        'preprocessing':dict(native_mpp=s['native_mpp'],model_input_mpp=[.5,.5],analyzed_bounds_level0=s['bounds_level0'],method='synthetic'),
        'tile_count':2,'fold':0,'threshold':.5,'patient_excluded_from_head_training_and_validation':True}
    request={k:e[k] for k in ('slide_sha256','prompt_id','checkpoint','checkpoint_sha256','encoder_sha256','fold','threshold')}
    write('request.json',request);e['request_sha256']=sha256(run/'request.json');write('execution.json',e)
    binding={k:s[k] for k in ('slide_sha256','model_input_sha256')}
    write('pred.json',{**binding,'class_order':labels,'tile_logits':[[0,1],[0,.5]],'slide_logits':[0,1]})
    write('result.json',{**m['inference'],**binding,'positive_score':1/(1+math.exp(-1)),'threshold':.5,'prediction':labels[1],'tile_count':2})
    m['wsi_coverage']={k:c[k] for k in ('sampling_policy','exclusions','model_aggregation')}
    m['wsi_coverage'].update(overview_reviewed=True,model_coverage_verified=True)
    m['artifacts'].update(scale_matched_input='features.npy',coverage_record='coverage.json',prediction='pred.json',result='result.json',wsi_request='request.json')
    pf=json.loads((run/'preflight.json').read_text());pf['source']={**binding,'prompt_id':s['prompt_id'],'input_profile':'wsi_tile_bag',
        'retained_wsi_verified':True,'tile_bag_verified':True,'remote_input_digest_verified':True};write('preflight.json',pf)
    save(run,m);return m


class WsiGateTests(unittest.TestCase):
    verify=roi.VirtualGateTests.verify
    rejected=roi.VirtualGateTests.rejected
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.run=Path(self.tmp.name)/'wsi';self.manifest=wsi_fixture(self.run)
    def tearDown(self):self.tmp.cleanup()
    def change(self,name,fn):
        p=self.run/name;d=json.loads(p.read_text());fn(d);p.write_text(json.dumps(d));save(self.run,self.manifest)
    def test_complete_wsi_and_no_physical_qc(self):
        result,out=self.verify();self.assertEqual(result,0,out)
    def test_retired_named_wsi_profiles_are_rejected(self):
        for profile in ('smmile_conch_spatial_v1', 'ignite_cptac_combined_v1'):
            with self.subTest(profile=profile):
                self.change('source_record.json', lambda d: d.update(wsi_output_profile=profile))
                self.change('execution.json', lambda d: d.update(wsi_output_profile=profile))
                self.rejected('Unsupported named WSI output profile')
    def test_wsi_source_tamper(self):
        (self.run/'source_asset.txt').write_text('changed');save(self.run,self.manifest);self.rejected('Retained WSI digest')
    def test_invented_score_rejected(self):
        self.change('result.json',lambda d:d.update(positive_score=.99));self.rejected('score differs')
    def test_wrong_label_rejected(self):
        self.change('result.json',lambda d:d.update(prediction='metastasis absent'));self.rejected('predicted label differs')
    def test_threshold_and_frozen_request(self):
        self.change('execution.json',lambda d:d.update(threshold=.9));self.rejected('request/execution mismatch')
    def test_missing_tile_logits(self):
        self.change('pred.json',lambda d:d.update(tile_logits=[[0,1]]));self.rejected('every tile')
    def test_invalid_and_duplicate_coordinates(self):
        self.change('coverage.json',lambda d:d['tiles'][1].update(bounds_level0=d['tiles'][0]['bounds_level0']));self.rejected('Duplicate WSI tile')
    def test_features_must_match_actual_rows(self):
        with (self.run/'features.npy').open('ab') as f:f.write(b'xx')
        save(self.run,self.manifest);self.rejected('feature bag digest');self.rejected('oversized feature bag')
    def test_wsi_profile_cannot_skip_input_checks(self):
        self.change('preflight.json',lambda d:d['source'].update(tile_bag_verified=False));self.rejected('tile_bag_verified must be true')


if __name__=='__main__':unittest.main()
