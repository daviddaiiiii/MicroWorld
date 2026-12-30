"""Source intake must choose a workflow before requesting acquisition details."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

TOOLS=Path(__file__).resolve().parents[1]/'pathology_harness'/'scripts'
sys.path.insert(0,str(TOOLS))
from pathology_setup import source_intake


class SourceRoutingTests(unittest.TestCase):
    def test_unresolved_source_asks_only_for_source(self):
        result=source_intake()
        self.assertEqual(result['status'],'NEEDS_SOURCE')
        self.assertNotIn('prompt_service',result)
        self.assertNotIn('missing_metadata',result)

    def test_physical_preserves_original_intake_and_boundary(self):
        result=source_intake('physical')
        self.assertEqual(result['missing_metadata'],['organ','stain','objective'])
        self.assertEqual(result['prompt_service'],'microscope')
        self.assertTrue(result['human_acquisition_qc_required'])
        self.assertFalse(result['agent_physical_control'])

    def test_virtual_has_no_objective_or_acquisition_qc(self):
        result=source_intake('virtual_slide',organ='provided organ')
        self.assertEqual(result['missing_metadata'],['stain'])
        self.assertEqual(result['prompt_service'],'virtual_viewer')
        self.assertEqual(result['workflow'],'pathology_harness/virtual_scanning.md')
        self.assertFalse(result['human_acquisition_qc_required'])
        self.assertFalse(result['objective_prompt_required'])
        self.assertTrue(result['agent_virtual_navigation'])
        self.assertFalse(result['agent_physical_control'])

    def test_gate_intake_cli_accepts_virtual_without_objective(self):
        result=subprocess.run([sys.executable,str(TOOLS/'pathology_intake.py'),'intake',
            '--source','virtual_slide','--organ','provided organ','--stain','provided stain'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'],'READY')


if __name__=='__main__':unittest.main()
