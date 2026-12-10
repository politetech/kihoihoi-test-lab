import json
import os
import tempfile
import unittest

from dashboard import load_runs, main, parse_junit, parse_report_json, render, stats

JUNIT = """<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="android-detox" tests="3" failures="1" errors="1" time="900">
  <testsuite name="android-detox" tests="3" failures="1" errors="1" time="900">
    <properties><property name="source_commit" value="0d19bff2"/></properties>
    <testcase classname="android-detox" name="onboarding" time="192"><system-out>attempts=1 mode=guest step=- avd=test api=35 abi=x86_64 kvm=on boot_s=70 network=ok</system-out></testcase>
    <testcase classname="android-detox" name="chat" time="913"><failure message="failed at ck-61">attempts=3 mode=account step=ck-61 avd=test api=35</failure></testcase>
    <testcase classname="android-detox" name="outfit" time="0"><error message="shard reported no result">attempts=0 mode=- step=-</error></testcase>
  </testsuite>
</testsuites>
"""


def write_run(root, run_id, meta, name=None, body=None):
    d = os.path.join(root, str(run_id))
    os.makedirs(d)
    with open(os.path.join(d, 'meta.json'), 'w') as f:
        json.dump(dict({'id': run_id, 'created_at': '2026-12-10T08:45:47Z', 'event': 'workflow_dispatch',
                        'conclusion': 'failure', 'head_branch': 'main', 'duration_s': 2000}, **meta), f)
    if name:
        with open(os.path.join(d, name), 'w') as f:
            f.write(body)


class DashboardTests(unittest.TestCase):
    def test_junit_fallback_classifies_cases(self):
        r = parse_junit(JUNIT)
        self.assertEqual(r['source'], '0d19bff2')
        self.assertEqual([(c['name'], c['cls'], c['step']) for c in r['cases']],
                         [('onboarding', 'PASS', '-'), ('chat', 'TEST', 'ck-61'), ('outfit', 'INFRA', '-')])

    def test_json_drops_anything_not_neutral(self):
        r = parse_report_json(json.dumps({'source': 'https://evil', 'cases': [
            {'name': 'chat', 'status': 'FAIL', 'attempts': 2, 'seconds': 10, 'step': 'Tap "Buy"', 'mode': 'x',
             'device': {'avd': 'test', 'token': 'abc', 'source_commit': 'f' * 40, 'abi': 'x86; rm'}},
            {'name': 'Secret Screen', 'status': 'PASS'}]}))
        self.assertEqual(r['source'], 'unknown')
        self.assertEqual(len(r['cases']), 1)
        c = r['cases'][0]
        self.assertEqual((c['step'], c['mode'], c['cls'], c['device']), ('-', '-', 'TEST', {'avd': 'test'}))

    def test_cancelled_runs_are_not_counted_as_infra_and_page_has_only_run_links(self):
        with tempfile.TemporaryDirectory() as root:
            runs_dir = os.path.join(root, 'runs')
            write_run(runs_dir, 2, {}, 'detox-android-junit.xml', JUNIT)
            write_run(runs_dir, 1, {'conclusion': 'cancelled', 'created_at': '2026-12-09T08:00:00Z'},
                      'detox-android-junit.xml', JUNIT.replace('failed at ck-61', 'x'))
            write_run(runs_dir, 3, {'conclusion': 'success', 'created_at': '2026-12-08T08:00:00Z'})
            runs = load_runs(runs_dir)
            self.assertEqual([r['id'] for r in runs], [2, 1])  # empty old success run dropped
            self.assertEqual(runs[1]['cases'][2]['cls'], 'CANCELLED')
            names, per_case, totals = stats(runs)
            self.assertEqual(totals['INFRA'], 1)
            self.assertEqual(per_case['chat']['pass_rate'], 0)
            page = render(runs, 'org/repo', 'off', 'now')
            links = {l for l in __import__('re').findall(r'https?://[^"]+', page)}
            self.assertTrue(all(l.startswith('https://github.com/org/repo/actions/') for l in links))
            self.assertIn('nightly <b>off</b>', page)
            out = os.path.join(root, 'site')
            self.assertEqual(main(['build', '--runs', runs_dir, '--out', out, '--repo', 'org/repo']), 0)
            self.assertTrue(os.path.isfile(os.path.join(out, 'index.html')))
            self.assertEqual(json.load(open(os.path.join(out, 'data.json')))['totals']['TEST'], 2)


class ConversationDashboardTests(unittest.TestCase):
    def test_turns_from_json_and_junit_render_without_text(self):
        r = parse_report_json(json.dumps({'cases': [{'name': 'chat-conversation', 'status': 'FAIL', 'attempts': 1,
            'seconds': 400, 'step': 'ck-832', 'mode': 'account',
            'turns': [{'n': 1, 'status': 'ok', 'seconds': 12}, {'n': 2, 'status': 'ok', 'seconds': 8},
                      {'n': 3, 'status': 'no-reply', 'seconds': 120}, {'n': 4, 'status': 'Hi <b>', 'seconds': 1}]}]}))
        self.assertEqual([t['status'] for t in r['cases'][0]['turns']], ['ok', 'ok', 'no-reply'])
        j = parse_junit(JUNIT.replace('step=ck-61 avd', 'step=ck-61 turns=ok:14,ok:9 avd'))
        self.assertEqual(j['cases'][1]['turns'], [{'n': 1, 'status': 'ok', 'seconds': 14},
                                                  {'n': 2, 'status': 'ok', 'seconds': 9}])
        run = {'id': 9, 'created_at': '2026-12-10T08:45:47Z', 'event': 'schedule', 'conclusion': 'failure',
               'branch': 'main', 'duration_s': 1, 'total_s': 1, 'source': 'unknown', 'source_label': 'UAT', **r}
        page = render([run], 'org/repo', 'on', 'now')
        self.assertIn('Conversation turns', page)
        self.assertIn('2/5 turns', page)
        self.assertIn('no-reply 120 s', page)
        self.assertNotIn('Hi <b>', page)


if __name__ == '__main__':
    unittest.main()
