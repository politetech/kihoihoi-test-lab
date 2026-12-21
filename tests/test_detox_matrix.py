import os
import tempfile
import unittest

import json

from detox_matrix import LOCALES, LOW_END, MATRIX_CASES, REFERENCE, SUBSET, configs, latin_configs, main, pick, plan
from detox_report import load_shards, report_json, summary_markdown, verdict

SHA = '33cad9e7288116950885d52cab763a785f4e35ee'


class MatrixTests(unittest.TestCase):
    def test_fifteen_configs_every_locale_on_every_api_and_tier(self):
        latin = latin_configs()
        cs = configs()
        self.assertEqual(len(latin), 15)
        self.assertEqual(len(cs), 16)
        self.assertEqual(len({c['id'] for c in cs}), 16)
        for locale in LOCALES:
            self.assertEqual(sum(c['locale'] == locale for c in latin), 5)
        for api in (31, 33, 34, 35, 36):
            self.assertEqual({c['locale'] for c in latin if c['api'] == api}, set(LOCALES))
        for tier in ('mid', 'good', 'strong'):
            self.assertEqual({c['locale'] for c in latin if c['tier'] == tier}, set(LOCALES))
        strong = next(c for c in cs if c['tier'] == 'strong')
        self.assertEqual((strong['ram_mb'], strong['screen'], strong['cores']), (8192, '1440x3120', 3))
        low = next(c for c in cs if c['id'] == LOW_END['id'])
        self.assertEqual((low['api'], low['tier'], low['ram_mb'], low['cores'], low['locale'], low['ordinal']),
                         (29, 'low', 2048, 2, 'en-GB', 15))
        self.assertTrue(all(c['cores'] <= 3 for c in cs))

    def test_subset_and_reference_are_real_configs_covering_all_locales(self):
        ids = {c['id'] for c in configs()}
        self.assertTrue(set(SUBSET) <= ids and REFERENCE in ids and LOW_END['id'] in ids)
        self.assertEqual({c['locale'] for c in pick('subset')}, set(LOCALES))
        self.assertEqual({c['tier'] for c in pick('subset')}, {'low', 'mid', 'good', 'strong'})
        self.assertEqual([c['id'] for c in pick('reference')], [REFERENCE])
        self.assertEqual([c['id'] for c in pick('full')][-1], LOW_END['id'])

    def test_plan_spans_matrix_cases_only_and_seeds_by_ordinal(self):
        shards = plan('full', ['chat-conversation', 'onboarding', 'chat-conversation'], 999_999)
        self.assertEqual(sum(s['case'] == 'chat-conversation' for s in shards), 16)
        self.assertEqual([s['shard'] for s in shards if s['case'] == 'onboarding'], [f'onboarding--{c}' for c in SUBSET])
        self.assertEqual(len(plan('full', 'onboarding chat chat-conversation inventory outfit'.split(), 1)), 28)
        self.assertEqual(len(plan('subset', 'onboarding chat chat-conversation inventory outfit'.split(), 1)), 16)
        self.assertEqual({s['id'] for s in plan('reference', ['onboarding', 'chat-conversation'], 1)}, {REFERENCE})
        self.assertIn('chat-conversation--a29-low-en-gb', [s['shard'] for s in plan('subset', ['chat-conversation'], 1)])
        first = shards[0]
        self.assertEqual((first['shard'], first['seed']), ('chat-conversation--a31-mid-en-gb', 999_999))
        self.assertEqual(shards[1]['seed'], 0)  # wraps below one million
        low = next(s for s in shards if s['id'] == LOW_END['id'])
        self.assertEqual(low['seed'], (999_999 + 15) % 1_000_000)
        self.assertIn('chat-conversation', MATRIX_CASES)
        with self.assertRaises(ValueError):
            plan('full', ['Bad Case'], 1)
        with self.assertRaises(ValueError):
            plan('everything', ['chat'], 1)

    def test_cli_rejects_bad_seed(self):
        with self.assertRaises(SystemExit):
            main(['--mode', 'subset', '--cases', 'chat', '--seed', '12; rm'])


class MatrixReportTests(unittest.TestCase):
    def write(self, root, shard, result, device='', turns=''):
        d = os.path.join(root, f'detox-shard-{shard}')
        os.makedirs(d)
        open(os.path.join(d, 'results.tsv'), 'w').write(result)
        open(os.path.join(d, 'device.env'), 'w').write(f'source_commit={SHA}\nsource_label=UAT\njob_start=100\njob_s=60\n' + device)
        if turns:
            open(os.path.join(d, 'turns.tsv'), 'w').write(turns)

    def test_matrix_grid_turns_and_unreported_shards(self):
        with tempfile.TemporaryDirectory() as root:
            self.write(root, 'chat-conversation--a34-mid-en-us', 'chat-conversation\tPASS\t1\t600\t-\taccount\n',
                       'config=a34-mid-en-us\ntier=mid\nlocale=en-US\ndevice_locale=en-US\nscenario=en-us-02\n'
                       'scenario_seed=12\nscreen=1080x2400\navd_ram_mb=4096\navd_cores=2\n',
                       ''.join(f'chat-conversation\t1\t{n}\tok\t{10 + n}\n' for n in range(1, 6)))
            self.write(root, 'chat-conversation--a31-good-ja-jp', 'chat-conversation\tFAIL\t2\t700\tck-832\taccount\n',
                       'config=a31-good-ja-jp\ntier=good\nlocale=ja-JP\ndevice_locale=ja-JP\nscenario=ja-jp-01\n',
                       'chat-conversation\t2\t1\tok\t20\nchat-conversation\t2\t2\tok\t21\n'
                       'chat-conversation\t2\t3\tno-reply\t120\n')
            self.write(root, 'chat-conversation--a29-low-en-gb', 'chat-conversation\tPASS\t1\t800\t-\taccount\n',
                       'config=a29-low-en-gb\ntier=low\nlocale=en-GB\ndevice_locale=en-US\nscenario=en-gb-01\n'
                       'scenario_seed=15\nscreen=1080x1920\navd_ram_mb=2048\navd_cores=2\n',
                       ''.join(f'chat-conversation\t1\t{n}\tok\t{20 + n}\n' for n in range(1, 6)))
            ids = ['chat-conversation--a34-mid-en-us', 'chat-conversation--a31-good-ja-jp',
                   'chat-conversation--a36-strong-en-gb', 'chat-conversation--a29-low-en-gb']
            shards = load_shards(root, ids, 'build')
            missing = shards[2]
            self.assertEqual((missing['case']['status'], missing['case']['step']), ('INFRA', 'infra-build'))
            self.assertEqual(missing['device']['locale'], 'en-GB')
            self.assertEqual(shards[3]['device']['tier'], 'low')
            ok, problems = verdict(shards)
            self.assertFalse(ok)
            self.assertIn('chat-conversation--a31-good-ja-jp: FAIL', problems)
            md = summary_markdown(shards, 'schedule', '4242')
            self.assertIn('scenario seed: `4242`', md)
            self.assertIn('| chat-conversation | API 34 · mid · en-US | PASS | PASS | 1 | 600 s | - | account | en-us-02 (seed 12) |', md)
            self.assertIn('| 31 | · | TEST at ck-832 · ja-JP · 20/21/x | · |', md)
            self.assertIn('| 34 | PASS · en-US · 11/12/13/14/15 | · | · |', md)
            self.assertIn('| 36 | · | · | INFRA at infra-build · en-GB · - |', md)
            self.assertIn('Low-end: PASS · API 29 · en-GB · 21/22/23/24/25', md)
            self.assertIn('| chat-conversation | API 31 · good · ja-JP | 2 | 2/5 | 20 s | 21 s | NO-REPLY (120 s) | - | - |', md)
            data = report_json(shards, 'schedule', 7, '4242')
            self.assertEqual(data['seed'], '4242')
            self.assertEqual(data['cases'][0]['shard'], 'chat-conversation--a34-mid-en-us')
            self.assertEqual(data['cases'][0]['device']['scenario'], 'en-us-02')
            json.dumps(data)


if __name__ == '__main__':
    unittest.main()
