import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

from detox_report import junit_xml, main, parse_results, summary_markdown

SHA = '33cad9e7288116950885d52cab763a785f4e35ee'


class DetoxReportTests(unittest.TestCase):
    def test_parse_keeps_only_neutral_values(self):
        cases = parse_results('chat\tFAIL\t3\t812\tck-07\taccount\n'
                              'Secret Screen\tweird\tx\t-1\tTap "Buy"\thttps://x\n')
        self.assertEqual(cases[0], {'name': 'chat', 'status': 'FAIL', 'attempts': 3, 'seconds': 812,
                                    'step': 'ck-07', 'mode': 'account'})
        self.assertEqual(cases[1], {'name': 'invalid-case', 'status': 'FAIL', 'attempts': 0, 'seconds': 0,
                                    'step': '-', 'mode': '-'})

    def test_summary_table_has_each_case_and_short_sha(self):
        cases = parse_results('onboarding\tPASS\t1\t300\t-\tguest\nchat\tPASS\t2\t900\tck-03\tguest\n'
                              'outfit\tFAIL\t2\t600\tck-11\taccount\n')
        md = summary_markdown(cases, SHA, 'schedule', 'UAT')
        self.assertIn('`33cad9e7` (UAT)', md)
        self.assertIn('| onboarding | PASS | 1 | 300 s | - | guest |', md)
        self.assertIn('| chat | PASS (retried) | 2 | 900 s | ck-03 (earlier attempt) | guest |', md)
        self.assertIn('| outfit | FAIL | 2 | 600 s | ck-11 | account |', md)
        self.assertIn('**2/3 passed.**', md)

    def test_no_results_is_reported_as_error(self):
        md = summary_markdown([], '', 'push', 'UAT')
        self.assertIn('No case results', md)
        self.assertIn('`unknown`', md)
        root = ET.fromstring(junit_xml([], ''))
        self.assertEqual(root.get('errors'), '1')

    def test_junit_counts_and_escapes(self):
        cases = parse_results('a\tPASS\t1\t10\t-\tguest\nb\tFAIL\t2\t20\tck-01\taccount\nc\tMISSING\t0\t0\t-\t-\n')
        root = ET.fromstring(junit_xml(cases, SHA))
        self.assertEqual((root.get('tests'), root.get('failures'), root.get('errors')), ('3', '1', '1'))
        self.assertEqual(root.find('.//property').get('value'), '33cad9e7')
        self.assertEqual(root.find(".//testcase[@name='b']/failure").get('message'), 'failed at ck-01')

    def test_main_appends_summary_and_writes_junit(self):
        with tempfile.TemporaryDirectory() as d:
            results, summary, junit = (os.path.join(d, n) for n in ('r.tsv', 's.md', 'j.xml'))
            with open(results, 'w') as f:
                f.write('chat\tPASS\t1\t5\t-\taccount\n')
            with open(summary, 'w') as f:
                f.write('previous\n')
            main(['--results', results, '--commit', SHA, '--trigger', 'repository_dispatch',
                  '--ref-label', 'UAT', '--summary', summary, '--junit', junit])
            text = open(summary).read()
            self.assertTrue(text.startswith('previous\n'))
            self.assertIn('| chat | PASS | 1 | 5 s | - | account |', text)
            ET.parse(junit)


if __name__ == '__main__':
    unittest.main()
