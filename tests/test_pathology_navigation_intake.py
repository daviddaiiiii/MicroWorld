"""Diagnostic navigation cannot become a model-free pathology route."""
import importlib.util,json,subprocess,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pathology_harness'/'scripts'))
from pathology_setup import task_intake
import pathology_method_gate as gate
from test_pathology_method_gate import fixture,evidence

REPO=Path(__file__).resolve().parents[1]

class NavigationIntakeTests(unittest.TestCase):
 def request(self,task='navigation'):
  return dict(schema_version=1,query='Select small fields to find colorectal metastasis',
              source_kind='virtual_slide',source_digest='synthetic',task_type=task)
 def test_relabeling_does_not_authorize_unverified_results(self):
  for task in ['navigation','acquisition_check','diagnostic_navigation','retrieval','region_selection','assessment']:
   with self.subTest(task=task):
    decision=task_intake({**self.request(task),'unvalidated':True,'pretend_wsi':True,'navigation_only':True})
    self.assertTrue(decision['pathology_workflow_required'])
    self.assertTrue(decision['model_results_require_verified_worker'])
    self.assertFalse(decision['agent_visual_region_selection_allowed'])
    self.assertFalse(decision['pathology_result_allowed'])
 def test_missing_or_unknown_intent_fails(self):
  for r in [{}, {**self.request(),'task_type':'free_visual_reasoning'}]:
   with self.assertRaises(ValueError):task_intake(r)
 def test_new_freeze_and_worker_entry_reject_missing_intake(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);registry=root/'registry.jsonl';registry.touch();plan,_=fixture(root,registry)
   del plan['task_intake'];(root/'method_plan.frozen.json').unlink();evidence(root,'plan.json',plan)
   with self.assertRaisesRegex(gate.GateError,'requires task_intake'):gate.freeze(root,root/'plan.json',registry)
   with self.assertRaises(gate.GateError):gate.require_task_intake(plan,root)
 def test_rebound_source_or_query_fails(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);r=self.request();plan={'query':r['query'],'source_digest':r['source_digest'],'task_intake':evidence(root,'request.json',r)}
   gate.require_task_intake(plan,root)
   for key in ['source_digest','query']:
    with self.assertRaises(gate.GateError):gate.require_task_intake({**plan,key:'changed'},root)
 def test_renamed_manual_trajectory_still_needs_worker(self):
  from pathology_method_gate import verify_result
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);registry=root/'registry.jsonl';registry.touch();fixture(root,registry)
   ref=evidence(root,'navigation.json',{'navigation_only':True,'unvalidated':True,'score':0.7,'trained_model_inference':False})
   with self.assertRaises(gate.GateError):verify_result(root,ref,{},registry)
 def test_actual_worker_rejects_legacy_plan_before_model_access(self):
  spec=importlib.util.spec_from_file_location('navigation_worker',REPO/'virtual-viewer/memory_worker.py')
  worker=importlib.util.module_from_spec(spec);spec.loader.exec_module(worker)
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)
   evidence(root,'method_plan.frozen.json',{'plan':{'query':'navigation only'}})
   with self.assertRaisesRegex(gate.GateError,'requires task_intake'):
    worker.method_preflight(root,root/'nonexistent_adapter.py')
 def test_unregistered_jpeg_source_is_rejected_at_intake(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);evidence(root,'request.json',{**self.request(),'source_kind':'thumbnail'})
   result=subprocess.run([sys.executable,str(REPO/'pathology_harness/scripts/pathology_intake.py'),'intake','--request',str(root/'request.json')],capture_output=True,text=True)
   self.assertEqual(result.returncode,1,result.stderr)
   decision=json.loads(result.stdout)
   self.assertEqual(decision['status'],'BLOCKED')
 def test_legacy_metadata_ready_does_not_authorize_pathology(self):
  from pathology_setup import source_intake
  decision=source_intake('virtual_slide','lymph node','H&E')
  self.assertEqual(decision['status'],'READY')
  self.assertTrue(decision['metadata_only'])
  self.assertTrue(decision['task_intake_required'])
  self.assertFalse(decision['pathology_result_allowed'])
 def test_intake_allows_unannotated_pixels_but_stops_checkpoints_and_prior_runs(self):
  detail={**self.request('assessment'),'required_labels':['healthy glands','in-situ tumor'],
          'model':'Virchow2','checkpoint':'/prior/dense_heads.pt','workflow':'full_harness'}
  decision=task_intake(detail)
  self.assertTrue(decision['request_scope_only'])
  self.assertTrue(decision['harness_gates_required'])
  gate=decision['preapproval_gate']
  self.assertEqual(gate['status'],'WAITING_USER')
  self.assertEqual(gate['order'],
                   ['route','task_intake','method_selection_proposal','user_decision'])
  for action in ('unannotated_specimen_pixels_after_intake',
                 'unannotated_specimen_overviews_after_intake'):
   self.assertIn(action,gate['allowed_before_approval'])
  for action in ('checkpoint_discovery','prior_run_inspection',
                 'prior_report_or_prediction_reading','model_input_acquisition','execution'):
   self.assertIn(action,gate['prohibited_before_approval'])
  self.assertNotIn('specimen_pixels',gate['prohibited_before_approval'])
  self.assertIn('WAITING_SELECTION_APPROVAL',decision['next_action'])
  self.assertIn('prior-artifact disclosure',decision['next_action'])

if __name__=='__main__':unittest.main()
