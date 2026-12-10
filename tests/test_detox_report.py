import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

from detox_report import junit_xml, load_shards, main, parse_device, parse_results, summary_markdown, verdict

SHA = '33cad9e7288116950885d52cab763a785f4e35ee'
DEVICE = (f'case={{case}}\nsource_commit={SHA}\nsource_label=UAT\nboot_s=48\navd=test\napi_level=35\n'
          'android_release=15\nsystem_image=system-images;android-35;google_apis;x86_64\nprofile=pixel_6\n'
          'abi=x86_64\nrunner_os=ubuntu24\nrunner_image=20261201.1\ncpus=4\nram_gb=16\nkvm=on\n'
          'network=ok\ndns=ok\nnetwork_wait_s=2\njob_start=1000\njob_s={job_s}\n')


def write_shard(root, name, result, job_s=900, device=None):
    d = os.path.join(root, f'detox-shard-{name}')
    os.makedirs(d)
    with open(os.path.join(d, 'results.tsv'), 'w') as f:
        f.write(result)
    with open(os.path.join(d, 'device.env'), 'w') as f:
        f.write(device if device is not None else DEVICE.format(case=name, job_s=job_s))


class DetoxReportTests(unittest.TestCase):
    def test_parse_keeps_only_neutral_values(self):
        cases = parse_results('chat\tFAIL\t3\t812\tck-07\taccount\n'
                              'Secret Screen\tweird\tx\t-1\tTap "Buy"\thttps://x\n')
        self.assertEqual(cases[0], {'name': 'chat', 'status': 'FAIL', 'attempts': 3, 'seconds': 812,
                                    'step': 'ck-07', 'mode': 'account'})
        self.assertEqual(cases[1], {'name': 'invalid-case', 'status': 'FAIL', 'attempts': 0, 'seconds': 0,
                                    'step': '-', 'mode': '-'})

    def test_device_drops_unknown_keys_and_values(self):
        d = parse_device('avd=test\napi_level=35\nkvm=maybe\ntoken=abc\nabi=x86_64; rm -rf\n')
        self.assertEqual(d, {'avd': 'test', 'api_level': '35'})

    def test_shards_read_back_by_name_and_missing_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tPASS\t1\t281\t-\taccount\n')
            write_shard(root, 'outfit', 'outfit\tPASS\t2\t537\tck-31\tguest\n', job_s=1500)
            shards = load_shards(root, ['onboarding', 'chat', 'outfit'])
            self.assertEqual(shards[0]['case']['status'], 'NO-RESULT')
            ok, problems = verdict(shards)
            self.assertFalse(ok)
            self.assertEqual(problems, ['onboarding: NO-RESULT'])
            md = summary_markdown(shards, 'schedule')
            self.assertIn('**FAIL: 2/3 cases passed**', md)
            self.assertIn('`33cad9e7` (UAT)', md)
            self.assertIn('total run time: 1500 s', md)
            self.assertIn('| outfit | PASS (retried) | 2 | 537 s | ck-31 (earlier attempt) | guest |', md)
            self.assertIn('| chat | test | 35 (Android 15) | system-images;android-35;google_apis;x86_64 | pixel_6 | '
                          'x86_64 | ubuntu24 20261201.1 | 4 vCPU / 16 GB | on | 48 s | ok, DNS ok (2 s) | 900 s |', md)
            root_xml = ET.fromstring(junit_xml(shards))
            self.assertEqual((root_xml.get('tests'), root_xml.get('failures'), root_xml.get('errors')), ('3', '0', '1'))

    def test_different_commits_fail(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'a', 'a\tPASS\t1\t5\t-\tguest\n')
            write_shard(root, 'b', 'b\tPASS\t1\t5\t-\tguest\n',
                        device=DEVICE.format(case='b', job_s=5).replace(SHA, 'f' * 40))
            ok, problems = verdict(load_shards(root, ['a', 'b']))
            self.assertFalse(ok)
            self.assertIn('shards tested different commits', problems[0])

    def test_main_passes_only_when_all_pass(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tPASS\t1\t5\t-\taccount\n')
            summary, junit = os.path.join(root, 's.md'), os.path.join(root, 'j.xml')
            with open(summary, 'w') as f:
                f.write('previous\n')
            args = ['--shards', root, '--expected', 'chat', '--trigger', 'repository_dispatch',
                    '--summary', summary, '--junit', junit]
            self.assertEqual(main(args), 0)
            self.assertTrue(open(summary).read().startswith('previous\n'))
            ET.parse(junit)
            write_shard(root, 'inventory', 'inventory\tFAIL\t2\t60\tck-04\taccount\n')
            self.assertEqual(main(args[:3] + ['chat inventory'] + args[4:]), 1)
            self.assertIn('| inventory | FAIL | 2 | 60 s | ck-04 | account |', open(summary).read())


if __name__ == '__main__':
    unittest.main()
