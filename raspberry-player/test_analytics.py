import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).parent / 'analytics'))
from gpu_trace import Activity, parse_event, union_duration


class ActivityTests(unittest.TestCase):
    def test_parses_both_engines_and_completion(self):
        begin = parse_event('labwc-42 [002] .... 100.123456: vc4_submit_cl: dev=0, BCL, seqno=88, 0x1..0x2')
        end = parse_event('<idle>-0 [001] d.h. 100.125456: vc4_bcl_end_irq: dev=0, seqno=88')
        self.assertEqual(begin, (100.123456, True, ('0', 'BCL', '88')))
        self.assertEqual(end, (100.125456, False, ('0', 'BCL', '88')))
        self.assertIsNone(parse_event('# trace header'))

    def test_overlapping_jobs_are_not_double_counted(self):
        self.assertAlmostEqual(union_duration([(0, 2), (1, 3)], 0, 4), 3)
        self.assertAlmostEqual(union_duration([(-10, 1), (2, 10)], 0, 3), 2)
        self.assertEqual(union_duration([], 0, 3), 0)

    def test_job_spanning_sample_boundaries(self):
        activity = Activity()
        key = ('0', 'RCL', '1')
        activity.add((1, True, key))
        self.assertEqual(activity.sample(0, 2)['busy_pct'], 50)
        activity.add((3, False, key))
        self.assertEqual(activity.sample(2, 4)['busy_pct'], 50)
        self.assertEqual(activity.sample(4, 6)['busy_pct'], 0)

    def test_loss_and_unfinished_jobs_report_unknown(self):
        activity = Activity()
        activity.lost(2)
        self.assertIsNone(activity.sample(2, 4)['busy_pct'])
        self.assertEqual(activity.sample(8, 10)['busy_pct'], 0)
        activity.add((10, True, ('0', 'BCL', '2')))
        self.assertIsNone(activity.sample(20, 22)['busy_pct'])

    def test_completion_of_job_started_before_attachment_is_ignored(self):
        activity = Activity()
        activity.add((1, False, ('0', 'RCL', '3')))
        self.assertEqual(activity.sample(0, 2)['busy_pct'], 0)


if __name__ == '__main__':
    unittest.main()
