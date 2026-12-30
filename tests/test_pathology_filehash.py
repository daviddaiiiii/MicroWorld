import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pathology_harness'/'scripts'))
from pathology_filehash import _stable_digest


class StableDigestTests(TestCase):
    def test_accepts_ctime_only_change_after_matching_second_read(self):
        before=(1,2,120,400,1000)
        with patch('pathology_filehash._read_hash',side_effect=['same','same']) as read, \
             patch('pathology_filehash._identity',side_effect=[(*before[:4],1001),(*before[:4],1002)]):
            self.assertEqual(_stable_digest('same-bytes-fixture',before),'same')
            self.assertEqual(read.call_count,2)

    def test_rejects_changed_bytes_or_changed_size(self):
        before=(1,2,120,400,1000)
        with patch('pathology_filehash._read_hash',side_effect=['first','second']), \
             patch('pathology_filehash._identity',side_effect=[(*before[:4],1001),(*before[:4],1002)]):
            with self.assertRaisesRegex(ValueError,'Evidence changed'):
                _stable_digest('changed-bytes-fixture',before)
        with patch('pathology_filehash._read_hash',return_value='first'), \
             patch('pathology_filehash._identity',return_value=(1,2,121,400,1001)):
            with self.assertRaisesRegex(ValueError,'Evidence changed'):
                _stable_digest('changed-size-fixture',before)
