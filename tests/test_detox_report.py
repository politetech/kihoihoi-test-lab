import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

import json

from detox_report import (classify, junit_xml, load_shards, main, parse_device, parse_results, sentry_hint,
                          summary_markdown, verdict)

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
            self.assertIn('**FAIL: 2/3 shards passed** (1 INFRA, 1 FLAKY)', md)
            self.assertIn('`33cad9e7` (UAT)', md)
            self.assertIn('total run time: 1500 s', md)
            self.assertIn('| outfit | - | PASS (retried) | FLAKY | 2 | 537 s | ck-31 (earlier attempt) | guest | - |', md)
            self.assertIn('| chat | - | test | 35 (Android 15) | system-images;android-35;google_apis;x86_64 | pixel_6 | ? | ? MB / ? | ? | '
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
            self.assertIn('| inventory | - | FAIL | TEST | 2 | 60 s | ck-04 | account | - |', open(summary).read())


if __name__ == '__main__':
    unittest.main()


class InfraClassificationTests(unittest.TestCase):
    def test_infra_is_reported_apart_from_test_failures(self):
        cases = parse_results('outfit\tINFRA\t0\t0\tinfra-build\t-\nchat\tFAIL\t3\t900\tck-61\taccount\n'
                              'x\tINFRA\t1\t5\tinfra-$(rm)\t-\n')
        self.assertEqual([classify(c) for c in cases], ['INFRA', 'TEST', 'INFRA'])
        self.assertEqual(cases[0]['step'], 'infra-build')
        self.assertEqual(cases[2]['step'], '-')

    def test_infra_fails_the_run_and_lands_in_junit_errors_and_json(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'outfit', 'outfit\tINFRA\t0\t0\tinfra-build\t-\n')
            write_shard(root, 'chat', 'chat\tFAIL\t3\t900\tck-61\taccount\n')
            summary, junit, js = (os.path.join(root, n) for n in ('s.md', 'j.xml', 'r.json'))
            args = ['--shards', root, '--expected', 'outfit chat', '--trigger', 'workflow_dispatch',
                    '--summary', summary, '--junit', junit, '--json', js, '--run', '123']
            self.assertEqual(main(args), 1)
            md = open(summary).read()
            self.assertIn('(1 TEST, 1 INFRA)', md)
            self.assertIn('| outfit | - | INFRA | INFRA | 0 | 0 s | infra-build | - | - |', md)
            x = ET.parse(junit).getroot()
            self.assertEqual((x.get('failures'), x.get('errors')), ('1', '1'))
            data = json.load(open(js))
            self.assertEqual(data['run'], 123)
            self.assertEqual([c['cls'] for c in data['cases']], ['INFRA', 'TEST'])
            self.assertNotIn('source_commit', data['cases'][0]['device'])
            self.assertEqual(data['source'], '33cad9e7')


class ConversationTurnsTests(unittest.TestCase):
    def test_turns_of_the_deciding_attempt_reach_summary_junit_and_json(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat-conversation', 'chat-conversation\tFAIL\t2\t700\tck-832\tguest\n')
            with open(os.path.join(root, 'detox-shard-chat-conversation', 'turns.tsv'), 'w') as f:
                f.write('chat-conversation\t1\t1\tok\t30\n'  # attempt 1: ignored
                        'chat-conversation\t2\t1\tok\t14\n'
                        'chat-conversation\t2\t2\tok\t9\n'
                        'chat-conversation\t2\t3\tno-reply\t120\n'
                        'chat-conversation\t2\t4\tleaked "text"\t5\n'
                        'other\t2\t1\tok\t1\n')
            summary, junit, js = (os.path.join(root, n) for n in ('s.md', 'j.xml', 'r.json'))
            main(['--shards', root, '--expected', 'chat-conversation', '--summary', summary, '--junit', junit,
                  '--json', js, '--run', '7'])
            md = open(summary).read()
            self.assertIn('| chat-conversation | - | 2 | 2/5 | 14 s | 9 s | NO-REPLY (120 s) | - | - |', md)
            self.assertNotIn('leaked', md)
            self.assertIn('turns=ok:14,ok:9,no-reply:120', open(junit).read())
            self.assertEqual([t['seconds'] for t in json.load(open(js))['cases'][0]['turns']], [14, 9, 120])


class EmulatorIgnoredTests(unittest.TestCase):
    def test_emulator_shards_do_not_fail_the_run_or_count_in_the_pass_rate(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tPASS\t1\t300\t-\taccount\n')
            write_shard(root, 'outfit', 'outfit\tPASS\t2\t300\tck-14\tguest\n')
            write_shard(root, 'inventory', 'inventory\tEMULATOR\t3\t400\temu-anr\taccount\n')
            summary, junit, js = (os.path.join(root, n) for n in ('s.md', 'j.xml', 'r.json'))
            args = ['--shards', root, '--expected', 'chat outfit inventory', '--summary', summary, '--junit', junit,
                    '--json', js, '--run', '9']
            self.assertEqual(main(args), 0)
            md = open(summary).read()
            self.assertIn('**PASS: 2/2 shards passed** (1 FLAKY) · pass rate 100% (2/2 judged) · 1 ignored (emulator)', md)
            self.assertIn('- inventory: emu-anr (render ANR on a starved emulator during a send)', md)
            self.assertIn('| inventory | - | IGNORED (emulator) | EMULATOR | 3 | 400 s | emu-anr | account | - |', md)
            x = ET.parse(junit).getroot()
            self.assertEqual((x.get('failures'), x.get('errors'), x.get('skipped')), ('0', '0', '1'))
            self.assertIsNotNone(x.find(".//testcase[@name='inventory']/skipped"))
            data = json.load(open(js))
            self.assertTrue(data['ok'])
            self.assertEqual((data['passed'], data['judged'], data['ignored']), (2, 2, 1))
            self.assertEqual(data['cases'][2]['cls'], 'EMULATOR')

    def test_a_fail_still_fails_next_to_ignored_shards(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tFAIL\t3\t900\tck-60\taccount\n')
            write_shard(root, 'outfit', 'outfit\tEMULATOR\t2\t20\temu-device\t-\n')
            shards = load_shards(root, ['chat', 'outfit'])
            ok, problems = verdict(shards)
            self.assertFalse(ok)
            self.assertEqual(problems, ['chat: FAIL'])
            self.assertIn('pass rate 0% (0/1 judged) · 1 ignored (emulator)', summary_markdown(shards, 'schedule'))

    def test_all_ignored_is_not_a_green_run(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tEMULATOR\t0\t0\temu-network\t-\n')
            ok, problems = verdict(load_shards(root, ['chat']))
            self.assertFalse(ok)
            self.assertIn('no shard produced a test result', problems[0])

    def test_emulator_steps_are_whitelisted(self):
        cases = parse_results('a\tEMULATOR\t1\t5\temu-system-anr\t-\nb\tEMULATOR\t1\t5\temu-$(x)\t-\n')
        self.assertEqual([(classify(c), c['step']) for c in cases], [('EMULATOR', 'emu-system-anr'), ('EMULATOR', '-')])


class SentryHintTests(unittest.TestCase):
    """A shard that did not pass first time gets its UTC window and a Sentry search of neutral tags."""
    START = 1796990400  # 2026-12-11 12:00:00 UTC

    def device(self, extra):
        return (DEVICE.format(case='chat', job_s=1800).replace('job_start=1000', f'job_start={self.START}')
                + extra)

    def test_failed_shard_gets_window_and_search_in_summary_and_json(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tFAIL\t3\t900\tck-60\taccount\n',
                        device=self.device('model=sdk_gphone64_x86_64\nsentry=on\nsentry_e2e_tags=yes\n'))
            write_shard(root, 'outfit', 'outfit\tPASS\t1\t300\t-\tguest\n',
                        device=self.device('model=sdk_gphone64_x86_64\nsentry=on\nsentry_e2e_tags=yes\n'))
            out = os.path.join(root, 'out')
            os.makedirs(out)
            main(['--shards', root, '--expected', 'chat outfit', '--summary', f'{out}/s.md', '--junit', f'{out}/j.xml',
                  '--json', f'{out}/r.json', '--run', '4242'])
            md = open(f'{out}/s.md').read()
            self.assertIn('Sentry: the app build reports to Sentry (environment staging).', md)
            self.assertIn('| chat | - | TEST | 2026-12-11 11:59 – 12:31 | '
                          '`environment:staging e2e_run:4242 device:sdk_gphone64_x86_64 os:"Android 15"` |', md)
            self.assertNotIn('| outfit | - | PASS | 2026', md)
            cases = {c['name']: c for c in json.load(open(f'{out}/r.json'))['cases']}
            self.assertEqual(cases['chat']['sentry']['from'], '2026-12-11 11:59')
            self.assertNotIn('sentry', cases['outfit'])

    def test_shard_tag_only_when_the_app_source_sets_it(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tFAIL\t3\t900\tck-60\taccount\n',
                        device=self.device('model=sdk_gphone64_x86_64\nsentry=on\nsentry_e2e_tags=yes\n'
                                           'sentry_e2e_shard=yes\n'))
            shards = load_shards(root, ['chat'])
            md = summary_markdown(shards, 'schedule', run=4242)
            self.assertIn('`environment:staging e2e_run:4242 e2e_shard:chat device:sdk_gphone64_x86_64 '
                          'os:"Android 15"`', md)
            device = shards[0]['device']
            self.assertNotIn('e2e_shard', sentry_hint(dict(device, sentry_e2e_shard='no'), 4242, 'chat')['query'])
            for bad in ('Chat', 'chat x', 'chat;rm', '-chat', ''):
                self.assertNotIn('e2e_shard', sentry_hint(device, 4242, bad)['query'])
            # The shard tag needs the run tag: without e2e_run support there is no e2e_shard either.
            self.assertNotIn('e2e_shard', sentry_hint(dict(device, sentry_e2e_tags='no'), 4242, 'chat')['query'])

    def test_no_run_tag_without_app_support_and_no_search_when_sentry_is_off(self):
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tFAIL\t1\t9\tck-01\tguest\n', device=self.device('sentry=on\nsentry_e2e_tags=no\n'))
            md = summary_markdown(load_shards(root, ['chat']), 'schedule', run=4242)
            self.assertIn('`environment:staging os:"Android 15"`', md)
        with tempfile.TemporaryDirectory() as root:
            write_shard(root, 'chat', 'chat\tFAIL\t1\t9\tck-01\tguest\n', device=self.device('sentry=off-dsn\nmodel=x; rm\n'))
            shards = load_shards(root, ['chat'])
            self.assertNotIn('model', shards[0]['device'])
            md = summary_markdown(shards, 'schedule', run=4242)
            self.assertIn('does NOT report: SENTRY_DSN is empty', md)
            self.assertNotIn('App errors in Sentry', md)
