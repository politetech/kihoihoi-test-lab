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


class MatrixDashboardTests(unittest.TestCase):
    def test_matrix_grid_keys_stats_by_shard_and_drops_bad_config(self):
        def case(cfg, status, step='-', turns=()):
            return {'name': 'chat-conversation', 'shard': f'chat-conversation--{cfg}', 'status': status, 'attempts': 1,
                    'seconds': 500, 'step': step, 'mode': 'account',
                    'device': {'config': cfg, 'tier': cfg.split('-')[1], 'locale': cfg[-5:-3] + '-' + cfg[-2:].upper(),
                               'device_locale': cfg[-5:-3] + '-' + cfg[-2:].upper(), 'scenario': 'ja-jp-03',
                               'api_level': cfg[1:3]},
                    'turns': [{'n': i + 1, 'status': st, 'seconds': sec} for i, (st, sec) in enumerate(turns)]}
        r = parse_report_json(json.dumps({'seed': '4242', 'cases': [
            case('a31-good-ja-jp', 'PASS', turns=[('ok', 11)] * 5),
            case('a34-mid-en-us', 'FAIL', 'ck-832', turns=[('ok', 9), ('ok', 8), ('no-reply', 120)]),
            case('a29-low-en-gb', 'PASS', turns=[('ok', 18)] * 5),
            {'name': 'onboarding', 'shard': 'onboarding--a35-mid-en-gb', 'status': 'PASS', 'attempts': 1, 'seconds': 90,
             'step': '-', 'mode': 'guest', 'device': {'config': 'a35-mid-en-gb', 'locale': 'en-GB', 'tier': 'mid'}},
            {'name': 'chat', 'shard': 'evil--a35-mid-en-gb', 'status': 'PASS', 'attempts': 1, 'seconds': 1, 'step': '-',
             'mode': 'guest', 'device': {'config': 'https://x', 'scenario': 'Hello there'}}]}))
        self.assertEqual(r['seed'], '4242')
        self.assertEqual([c['shard'] for c in r['cases']], ['chat-conversation--a31-good-ja-jp',
                         'chat-conversation--a34-mid-en-us', 'chat-conversation--a29-low-en-gb',
                         'onboarding--a35-mid-en-gb', 'chat'])
        self.assertEqual(r['cases'][2]['device']['tier'], 'low')
        self.assertEqual(r['cases'][4]['device'], {})
        run = {'id': 11, 'created_at': '2026-12-11T19:00:00Z', 'event': 'schedule', 'conclusion': 'failure',
               'branch': 'main', 'duration_s': 1, 'total_s': 1, 'source': 'unknown', 'source_label': 'UAT', **r}
        names, per_case, _ = stats([run])
        self.assertEqual(per_case['chat-conversation--a34-mid-en-us']['label'], 'chat-conversation · API 34 · mid · en-US')
        page = render([run], 'org/repo', 'on', 'now')
        self.assertIn('Configuration matrix · chat-conversation · run #11', page)
        self.assertIn('TEST FAIL ck-832', page)
        self.assertIn('11s 11s 11s 11s 11s', page)
        self.assertIn('Low-end · API 29 · low · en-GB', page)
        self.assertIn('median of passed turns · ja-JP', page)
        self.assertNotIn('Hello there', page)
        # Cockpit: master lamp red for a test failure, 15 matrix cells plus low-end (3 with data), gauges, incident, overlay.
        cockpit = page.split('<div id="data"')[0]
        self.assertIn('<i class="lamp c-TEST "></i><div><b>TEST FAIL</b>', cockpit)
        self.assertEqual(cockpit.count('class="cell2'), 16)
        self.assertEqual(cockpit.count('class="cell2 none"'), 13)
        self.assertIn('API 29 · 2 GB · en-GB', cockpit)
        self.assertIn('TEST FAIL ck-832', cockpit)
        self.assertIn('Most failed turn: <b>T3</b> (1× · no-reply)', cockpit)
        self.assertIn('<span class="big">ck-832</span>', cockpit)
        self.assertIn('href="#data"', cockpit)
        self.assertEqual(cockpit.count('class="gauge"'), 5)
        links = set(__import__('re').findall(r'https?://[^"]+', page))
        self.assertTrue(all(l.startswith('https://github.com/org/repo/actions/') for l in links))


if __name__ == '__main__':
    unittest.main()


class EmulatorDashboardTests(unittest.TestCase):
    def test_ignored_shards_are_grey_and_out_of_the_pass_rate(self):
        report = {'source': '0d19bff2', 'source_label': 'UAT', 'cases': [
            {'name': 'chat', 'shard': 'chat', 'status': 'PASS', 'attempts': 1, 'seconds': 10, 'step': '-', 'mode': 'guest'},
            {'name': 'outfit', 'shard': 'outfit', 'status': 'FAIL', 'attempts': 2, 'seconds': 10, 'step': 'ck-14', 'mode': 'guest'},
            {'name': 'inventory', 'shard': 'inventory', 'status': 'EMULATOR', 'attempts': 3, 'seconds': 10,
             'step': 'emu-anr', 'mode': 'guest'}]}
        with tempfile.TemporaryDirectory() as root:
            runs_dir = os.path.join(root, 'runs')
            write_run(runs_dir, 5, {}, 'detox-android-report.json', json.dumps(report))
            runs = load_runs(runs_dir)
            self.assertEqual([c['cls'] for c in runs[0]['cases']], ['PASS', 'TEST', 'EMULATOR'])
            names, per_case, totals = stats(runs)
            self.assertEqual((totals['EMULATOR'], totals['TEST']), (1, 1))
            self.assertIsNone(per_case['inventory']['pass_rate'])
            page = render(runs, 'o/r', 'on', 'now')
            self.assertIn('<div><label>Pass rate</label><b>50%</b></div>', page)
            self.assertIn('<div><label>Ignored</label><b style="color:var(--emu)">1</b></div>', page)
            self.assertIn('class="cell c-EMULATOR"', page)
            self.assertIn('--emu:#7d8796', page)
            self.assertIn('render ANR on a starved emulator during a send', page)

    def test_failed_case_card_shows_its_sentry_window_and_search(self):
        dev = {'job_start': '1796990400', 'job_s': '600', 'model': 'sdk_gphone64_x86_64', 'android_release': '14',
               'sentry': 'on', 'sentry_e2e_tags': 'yes'}
        report = {'source': '0d19bff2', 'source_label': 'UAT', 'cases': [
            {'name': 'chat', 'shard': 'chat', 'status': 'PASS', 'attempts': 1, 'seconds': 10, 'step': '-', 'mode': 'guest',
             'device': dev},
            {'name': 'outfit', 'shard': 'outfit', 'status': 'FAIL', 'attempts': 2, 'seconds': 10, 'step': 'ck-14',
             'mode': 'guest', 'device': dev}]}
        with tempfile.TemporaryDirectory() as root:
            runs_dir = os.path.join(root, 'runs')
            write_run(runs_dir, 77, {}, 'detox-android-report.json', json.dumps(report))
            page = render(load_runs(runs_dir), 'o/r', 'on', 'now')
            self.assertEqual(page.count('<dt>sentry</dt>'), 1)
            self.assertIn('2026-12-11 11:59 – 12:11 UTC · <code class="mono" title="Sentry search for this shard">'
                          'environment:staging e2e_run:77 device:sdk_gphone64_x86_64 os:&quot;Android 14&quot;</code>', page)

    def test_junit_skipped_reads_back_as_emulator(self):
        xml = JUNIT.replace('<error message="shard reported no result">attempts=0 mode=- step=-</error>',
                            '<skipped message="ignored: emu-device"/><system-out>attempts=1 mode=- step=emu-device</system-out>')
        self.assertEqual(parse_junit(xml)['cases'][2]['cls'], 'EMULATOR')


IOS_REPORT = json.dumps({
    'platform': 'ios', 'source': '68c770aa', 'source_label': 'UAT', 'seed': '478789', 'total_s': 2600,
    'ios': {'build_s': 524, 'boot_s': 90, 'ccache_direct_cache_hit': 2698, 'ccache_cache_miss': 5, 'xcode': '26.3',
            'ios': '18.6', 'simulator': 'iPhone 16 Pro', 'sentry': 'on', 'token': 'abc', 'ort_local': 'x; rm'},
    'cases': [{'name': 'onboarding', 'status': 'PASS', 'attempts': 1, 'seconds': 358, 'step': '-', 'mode': 'guest'},
              {'name': 'chat', 'status': 'FAIL', 'attempts': 2, 'seconds': 1227, 'step': 'ck-65', 'mode': 'account'}]})


class IosDashboardTests(unittest.TestCase):
    def test_ios_report_keeps_only_neutral_facts(self):
        r = parse_report_json(IOS_REPORT)
        self.assertEqual(r['ios'], {'build_s': '524', 'boot_s': '90', 'ccache_direct_cache_hit': '2698',
                                    'ccache_cache_miss': '5', 'xcode': '26.3', 'ios': '18.6',
                                    'simulator': 'iPhone 16 Pro', 'sentry': 'on'})
        self.assertEqual([(c['name'], c['cls'], c['step']) for c in r['cases']],
                         [('onboarding', 'PASS', '-'), ('chat', 'TEST', 'ck-65')])

    def test_ios_runs_get_their_own_panel_and_stay_out_of_android_stats(self):
        with tempfile.TemporaryDirectory() as root:
            runs_dir = os.path.join(root, 'runs')
            write_run(runs_dir, 2, {}, 'detox-android-junit.xml', JUNIT)
            write_run(runs_dir, 5, {'platform': 'ios', 'created_at': '2026-12-15T06:23:00Z'},
                      'detox-ios-report.json', IOS_REPORT)
            write_run(runs_dir, 4, {'platform': 'ios', 'created_at': '2026-12-14T06:23:00Z'})  # no report: dropped
            runs = load_runs(runs_dir)
            self.assertEqual([(r['id'], r['platform']) for r in runs], [(5, 'ios'), (2, 'android')])
            page = render(runs, 'org/repo', 'on', 'now')
            self.assertIn('id="ios"', page)
            self.assertIn('iPhone 16 Pro iOS 18.6', page)
            self.assertIn('ccache 2698 hit / 5 miss', page)
            self.assertIn('TEST FAIL ck-65', page)
            self.assertNotIn('token', page)
            self.assertIn('actions/workflows/detox-ios.yml', page)
            self.assertIn('RUN #2', page)  # the Android cockpit still shows the Android run
            out = os.path.join(root, 'site')
            self.assertEqual(main(['build', '--runs', runs_dir, '--out', out, '--repo', 'org/repo']), 0)
            data = json.load(open(os.path.join(out, 'data.json')))
            self.assertEqual(data['totals']['TEST'], 1)  # chat ck-61 on Android only
            self.assertEqual({r['platform'] for r in data['runs']}, {'android', 'ios'})

    def test_page_without_ios_runs_says_so(self):
        page = render([], 'org/repo', 'on', 'now')
        self.assertIn('No iOS run with a public report yet.', page)
