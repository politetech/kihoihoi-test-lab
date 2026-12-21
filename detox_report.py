"""Neutral public report for the private Android Detox run.

Each matrix shard (one case on one emulator configuration, see detox_matrix.py) uploads a folder
named after its shard id (`<case>--<config>`, or just `<case>` for runs from before the matrix) with:
  results.tsv  one line: name, status, attempts, seconds, step, mode
  device.env   key=value device and runner facts
The report job reads every expected shard back by name and fails closed: a missing shard, a
non-PASS case (other than EMULATOR, see below) or shards that tested different commits fail the run.
Only neutral values are accepted (lower-case case names, PASS/FAIL/INFRA/EMULATOR/MISSING, integers,
ck-NN, infra-<stage> or emu-<reason> labels,
guest/account and whitelisted device keys); anything else is replaced so app text cannot reach a
public report.

The configuration facts (API, tier, requested and applied locale, scenario id and seed) are part of
device.env. A conversation case can also write turns.tsv (case, attempt, turn, status, seconds); the report
keeps the turns of the attempt that decided the case.

Every case also gets a class: PASS, FLAKY (passed after a retry), TEST (the private test failed at a
ck step), INFRA (the runner lost it: source fetch, dependency download, build, APK hand-over or
launch) or MISSING. INFRA still fails the run, but is reported apart from test failures.

EMULATOR (ignored) is a case lost to the emulator or the CI host, decided by fixed rules on the
runner (detox_attempt.py and the shard job; see README): emulator offline or dead, no DNS, never
booted, job timeout with no test result, a system ANR before any ck step, or a render-thread ANR on a
2-core emulator during a chat send while the app neither crashed nor threw. It neither fails the run
nor counts in the pass rate (pass / (pass + test failures)); it is listed with its reason. A run in
which no shard produced a judged result still fails.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from xml.sax.saxutils import quoteattr

STATUSES = {'PASS', 'FAIL', 'INFRA', 'EMULATOR', 'MISSING', 'NO-RESULT'}
STEP_RE = r'ck-[0-9]{1,3}|unlabeled|infra-[a-z]{1,20}|emu-[a-z-]{1,20}|-'
MODES = {'guest', 'account', '-'}
CASE_RE = r'[a-z][a-z-]{0,39}'
CONFIG_RE = r'a[0-9]{2}-(low|mid|good|strong)-[a-z]{2}-[a-z]{2}'
SHARD_RE = rf'{CASE_RE}(--{CONFIG_RE})?'
LOCALE_RE = r'[a-z]{2}-[A-Z]{2}'
TIERS = ('mid', 'good', 'strong')
DEVICE_KEYS = {
    'case': CASE_RE,
    'source_commit': r'[0-9a-f]{40}',
    'source_label': r'UAT|pinned',
    'avd': r'[A-Za-z0-9_.-]{1,40}',
    'api_level': r'[0-9]{1,3}',
    'android_release': r'[0-9.]{1,10}',
    'system_image': r'system-images;android-[0-9]{1,3};[a-z_]{1,30};[a-z0-9_]{1,12}',
    'profile': r'[a-z0-9_]{1,30}',
    'abi': r'[a-z0-9_-]{1,20}',
    'runner_os': r'[a-z0-9]{1,20}',
    'runner_image': r'[0-9.]{1,20}',
    'cpus': r'[0-9]{1,3}',
    'ram_gb': r'[0-9]{1,4}',
    'kvm': r'on|off',
    'boot_s': r'[0-9]{1,6}',
    'network': r'ok|no-ping',
    'dns': r'ok|fail',
    'network_gate': r'ok|blocked',
    'network_wait_s': r'[0-9]{1,6}',
    'job_start': r'[0-9]{1,12}',
    'job_s': r'[0-9]{1,6}',
    'config': CONFIG_RE,
    'tier': r'low|mid|good|strong',
    'locale': LOCALE_RE,
    'device_locale': LOCALE_RE,
    'locale_gate': r'ok|blocked',
    'screen': r'[0-9]{3,4}x[0-9]{3,4}',
    'avd_ram_mb': r'[0-9]{3,5}',
    'avd_cores': r'[0-9]{1,2}',
    'guest_ram_gb': r'[0-9]{1,2}',
    'guest_cpus': r'[0-9]{1,2}',
    'scenario': r'[a-z]{2}-[a-z]{2}-[0-9]{2}',
    'scenario_seed': r'[0-9]{1,7}',
    'reply_script': r'[0-9]/[0-9]',
    'settle_s': r'[0-9]{1,4}',
    # Emulator model as Sentry's `device` tag shows it, and whether the build reports to Sentry.
    'model': r'[A-Za-z0-9_.-]{1,40}',
    'sentry': r'on|off-dsn|off-env|other-env',
    'sentry_e2e_tags': r'yes|no',
    'sentry_e2e_shard': r'yes|no',
}
SENTRY_STATES = {'on': 'reports to Sentry (environment staging)',
                 'off-dsn': 'does NOT report: SENTRY_DSN is empty in the build configuration',
                 'off-env': 'does NOT report: ENVIRONMENT is not production, staging or qa',
                 'other-env': 'reports to Sentry, but not under environment staging'}


def _clean(value, pattern, fallback):
    return value if re.fullmatch(pattern, value or '') else fallback


def parse_results(text):
    cases = []
    for line in text.splitlines():
        if not line.strip():
            continue
        name, status, attempts, seconds, step, mode = (line.split('\t') + [''] * 6)[:6]
        cases.append({
            'name': _clean(name, CASE_RE, 'invalid-case'),
            'status': status if status in STATUSES else 'FAIL',
            'attempts': int(_clean(attempts, r'[0-9]{1,2}', '0')),
            'seconds': int(_clean(seconds, r'[0-9]{1,6}', '0')),
            'step': _clean(step, STEP_RE, '-'),
            'mode': mode if mode in MODES else '-',
        })
    return cases


TURN_STATUSES = {'ok', 'send-failed', 'no-reply', 'disconnected', 'empty', 'unreadable'}


def parse_turns(text, name, attempt):
    """Turns of one case attempt, in order; anything not neutral is dropped."""
    turns = {}
    for line in text.splitlines():
        parts = line.split('\t')
        if len(parts) != 5 or parts[0] != name or parts[1] != str(attempt):
            continue
        _, _, n, status, seconds = parts
        if re.fullmatch(r'[1-9]', n) and status in TURN_STATUSES and re.fullmatch(r'[0-9]{1,4}', seconds):
            turns[int(n)] = {'n': int(n), 'status': status, 'seconds': int(seconds)}
    return [turns[k] for k in sorted(turns)]


def parse_device(text):
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition('=')
        if sep and key in DEVICE_KEYS and re.fullmatch(DEVICE_KEYS[key], value):
            out[key] = value
    return out


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read(65536)
    except OSError:
        return ''


def shard_case(shard_id):
    return shard_id.split('--', 1)[0]


def load_shards(root, expected, infra_stage=''):
    """One entry per expected shard, read back by shard id; missing data fails closed. A shard with no
    result after a failed shared build is INFRA at that stage (`infra_stage`, e.g. 'build')."""
    shards = []
    for shard_id in expected:
        name = shard_case(shard_id)
        folder = os.path.join(root, f'detox-shard-{shard_id}')
        results = [c for c in parse_results(_read(os.path.join(folder, 'results.tsv'))) if c['name'] == name]
        device = parse_device(_read(os.path.join(folder, 'device.env')))
        case = results[0] if results else {'name': name, 'status': 'NO-RESULT', 'attempts': 0, 'seconds': 0,
                                          'step': '-', 'mode': '-'}
        if not results and re.fullmatch(r'[a-z]{1,20}', infra_stage or ''):
            case.update(status='INFRA', step=f'infra-{infra_stage}')
        if '--' in shard_id:
            # The planned configuration is known even when the shard never reported.
            config = shard_id.split('--', 1)[1]
            device.setdefault('config', config)
            device.setdefault('tier', config.split('-')[1])
            device.setdefault('locale', config.split('-', 2)[2][:2] + '-' + config.split('-', 2)[2][3:].upper())
        turns = parse_turns(_read(os.path.join(folder, 'turns.tsv')), name, case['attempts'])
        if turns:
            case['turns'] = turns
        shards.append({'shard': shard_id, 'case': case, 'device': device})
    return shards


# Classes that are a test verdict on the app (the pass rate's denominator) and the ignored one.
JUDGED = ('PASS', 'FLAKY', 'TEST')
IGNORED = 'EMULATOR'
EMU_REASONS = {'emu-device': 'emulator offline or dead', 'emu-network': 'emulator had no DNS',
               'emu-boot': 'emulator did not boot', 'emu-timeout': 'job timed out with no test result',
               'emu-anr': 'render ANR on a starved emulator during a send',
               'emu-system-anr': 'system app not responding before the first step'}


def classify(case):
    """PASS, FLAKY, TEST, INFRA, EMULATOR or MISSING (NO-RESULT is a shard that never reported: INFRA)."""
    status = case['status']
    if status == 'PASS':
        return 'FLAKY' if case['attempts'] > 1 else 'PASS'
    if status == 'EMULATOR':
        return IGNORED
    if status in ('INFRA', 'NO-RESULT'):
        return 'INFRA'
    if status == 'MISSING':
        return 'MISSING'
    return 'TEST'


def short_sha(commit):
    return commit[:8] if re.fullmatch(r'[0-9a-f]{40}', commit or '') else 'unknown'


def _int(d, key):
    return int(d.get(key, '0') or 0)


def pass_rate(shards):
    """(passed, judged, ignored): pass rate = passed / judged; EMULATOR, INFRA and MISSING are not judged."""
    classes = [classify(s['case']) for s in shards]
    passed = sum(c in ('PASS', 'FLAKY') for c in classes)
    return passed, sum(c in JUDGED for c in classes), classes.count(IGNORED)


def emu_reason(step):
    return EMU_REASONS.get(step, 'emulator or CI host')


def verdict(shards):
    """(ok, problems): ok only when every case passed or was ignored as EMULATOR, at least one shard was
    judged, and all shards tested one commit."""
    problems = []
    for s in shards:
        if s['case']['status'] not in ('PASS', 'EMULATOR'):
            problems.append(f"{s.get('shard', s['case']['name'])}: {s['case']['status']}")
    if shards and all(s['case']['status'] == 'EMULATOR' for s in shards):
        problems.append('no shard produced a test result (all ignored as EMULATOR)')
    commits = {s['device'].get('source_commit') for s in shards if s['device'].get('source_commit')}
    if len(commits) > 1:
        problems.append('shards tested different commits: ' + ', '.join(sorted(short_sha(c) for c in commits)))
    if shards and not commits:
        problems.append('source commit unknown')
    return not problems, problems


def config_label(device):
    """`API 34 · mid · en-US` for a matrix shard, '-' for a run from before the matrix."""
    if not device.get('config'):
        return '-'
    api = device['config'].split('-')[0][1:]
    return f"API {api} · {device.get('tier', '?')} · {device.get('locale', '?')}"


def _utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d %H:%M')


SHARD_TAG_RE = re.compile(r'[a-z0-9][a-z0-9-]{0,79}')


def sentry_hint(device, run=0, shard=None):
    """Where a shard's app events are in Sentry: the shard's UTC time window (minute precision, one
    minute of margin each side) and a search built from neutral tags only: the e2e run tag (only when
    the build's app source sets it, `sentry_e2e_tags=yes`), the shard tag (only when the source also
    sets it, `sentry_e2e_shard=yes`), the emulator model (Sentry's `device` tag) and the Android
    version (`os` tag).
    None when the shard has no start time."""
    start = _int(device, 'job_start')
    if not start:
        return None
    end = start + _int(device, 'job_s')
    terms = ['environment:staging']
    if device.get('sentry_e2e_tags') == 'yes' and re.fullmatch(r'[0-9]{1,15}', str(run or '')) and int(run):
        terms.append(f'e2e_run:{int(run)}')
        if device.get('sentry_e2e_shard') == 'yes' and shard and SHARD_TAG_RE.fullmatch(str(shard)):
            terms.append(f'e2e_shard:{shard}')
    if device.get('model'):
        terms.append(f"device:{device['model']}")
    if device.get('android_release'):
        terms.append(f'os:"Android {device["android_release"]}"')
    return {'from': _utc(start - 60), 'to': _utc(end + 60), 'query': ' '.join(terms)}


def _turn_cell(t):
    return f"{t['seconds']} s" if t['status'] == 'ok' else f"{t['status'].upper()} ({t['seconds']} s)"


def _run_window(shards):
    starts = [_int(s['device'], 'job_start') for s in shards if _int(s['device'], 'job_start')]
    ends = [_int(s['device'], 'job_start') + _int(s['device'], 'job_s') for s in shards if _int(s['device'], 'job_start')]
    return (min(starts) if starts else 0), ((max(ends) - min(starts)) if starts else 0)


def window_text(hint):
    """`2026-12-11 11:20 – 11:58`, with the end date only when it differs."""
    same_day = hint['to'][:10] == hint['from'][:10]
    return f"{hint['from']} – {hint['to'][11:] if same_day else hint['to']}"


def sentry_markdown(shards, run=0):
    """Build-level Sentry state and, for every shard that did not pass first time, where its app
    events are in Sentry. Neutral only: UTC times and tag filters, never event content."""
    states = sorted({s['device']['sentry'] for s in shards if s['device'].get('sentry')})
    lines = []
    if states:
        lines += ['', 'Sentry: the app build ' + '; '.join(SENTRY_STATES[x] for x in states) + '.']
    rows = [(s, sentry_hint(s['device'], run, s.get('shard'))) for s in shards if classify(s['case']) != 'PASS']
    rows = [(s, h) for s, h in rows if h]
    if rows and states != ['off-dsn'] and states != ['off-env']:
        lines += ['', '#### App errors in Sentry (shards that did not pass first time)', '',
                  'Search the app project in Sentry within the window (UTC). Events of an E2E build also carry '
                  '`e2e:true`; the search uses `e2e_run` and `e2e_shard` only when the build\'s app source sets them.', '',
                  '| Case | Configuration | Class | Window (UTC) | Sentry search |', '| --- | --- | --- | --- | --- |']
        for s, h in rows:
            lines.append(f"| {s['case']['name']} | {config_label(s['device'])} | {classify(s['case'])} | "
                         f"{window_text(h)} | `{h['query']}` |")
    return lines


def matrix_markdown(shards):
    """API x tier grid of the matrix shards: result, locale, failing turn and per-turn reply times."""
    grid = [s for s in shards if s['device'].get('config')]
    by_case = {}
    for s in grid:
        by_case.setdefault(s['case']['name'], []).append(s)
    lines = []
    for name, rows in by_case.items():
        if len(rows) < 2:
            continue
        grid_rows = [s for s in rows if s['device'].get('tier') != 'low']
        low_rows = [s for s in rows if s['device'].get('tier') == 'low']
        apis = sorted({int(s['device']['config'].split('-')[0][1:]) for s in grid_rows})
        lines += ['', f'#### Configuration matrix: {name} (result · locale · reply seconds per turn)', '',
                  '| API | ' + ' | '.join(f'{t}' for t in TIERS) + ' |', '| --- | --- | --- | --- |']
        for api in apis:
            cells = []
            for tier in TIERS:
                s = next((x for x in grid_rows if x['device']['config'].startswith(f'a{api}-{tier}-')), None)
                if not s:
                    cells.append('·')
                    continue
                c, d = s['case'], s['device']
                cls = classify(c)
                turns = c.get('turns') or []
                times = '/'.join(str(t['seconds']) if t['status'] == 'ok' else 'x' for t in turns) or '-'
                fail = f" at {c['step']}" if cls in ('TEST', 'INFRA', IGNORED) and c['step'] != '-' else ''
                script = f" · script {d['reply_script']}" if d.get('reply_script') else ''
                cells.append(f"{cls}{fail} · {d.get('locale', '?')} · {times}{script}")
            lines.append(f'| {api} | ' + ' | '.join(cells) + ' |')
        for s in low_rows:
            c, d = s['case'], s['device']
            cls = classify(c)
            turns = c.get('turns') or []
            times = '/'.join(str(t['seconds']) if t['status'] == 'ok' else 'x' for t in turns) or '-'
            fail = f" at {c['step']}" if cls in ('TEST', 'INFRA', IGNORED) and c['step'] != '-' else ''
            script = f" · script {d['reply_script']}" if d.get('reply_script') else ''
            lines += ['', f"Low-end: {cls}{fail} · API {d['config'].split('-')[0][1:]} · {d.get('locale', '?')} · {times}{script}"]
    return lines


def summary_markdown(shards, trigger, seed='', run=0):
    trigger = _clean(trigger, r'[a-z_]{1,40}', 'unknown')
    seed = _clean(seed, r'[0-9]{1,7}', '')
    commits = sorted({s['device'].get('source_commit', '') for s in shards} - {''})
    labels = sorted({s['device'].get('source_label', '') for s in shards} - {''})
    _, total = _run_window(shards)
    ok, problems = verdict(shards)
    passed, judged, ignored = pass_rate(shards)
    classes = [classify(s['case']) for s in shards]
    counts = ', '.join(f'{classes.count(k)} {k}' for k in ('TEST', 'INFRA', 'FLAKY', 'MISSING') if classes.count(k))
    rate = f'{round(100 * passed / judged)}%' if judged else '–'
    lines = ['### Android Detox results', '',
             f"**{'PASS' if ok else 'FAIL'}: {passed}/{len(shards) - ignored} shards passed**" + (f' ({counts})' if counts else '')
             + f' · pass rate {rate} ({passed}/{judged} judged) · {ignored} ignored (emulator)'
             + " · koitomo-mobile "
             + ', '.join(f'`{short_sha(c)}`' for c in commits or ['']) + f" ({', '.join(labels) or 'unknown'})"
             + f' · trigger: {trigger} · total run time: {total} s'
             + (f' · scenario seed: `{seed}` (dispatch with `scenario_seed={seed}` to replay)' if seed else ''), '']
    for p in problems:
        lines.append(f'- {p}')
    if problems:
        lines.append('')
    emu = [s for s in shards if classify(s['case']) == IGNORED]
    if emu:
        lines.append('Ignored as EMULATOR (not counted as failures):')
        lines += [f"- {s.get('shard', s['case']['name'])}: {s['case']['step']} ({emu_reason(s['case']['step'])})" for s in emu]
        lines.append('')
    lines += ['| Case | Configuration | Result | Class | Attempts | Duration | Failing step | Mode | Scenario |',
              '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for s in shards:
        c, d = s['case'], s['device']
        if c['status'] == 'PASS':
            result = 'PASS' if c['attempts'] <= 1 else 'PASS (retried)'
            step = f"{c['step']} (earlier attempt)" if c['attempts'] > 1 and c['step'] != '-' else '-'
        elif c['status'] == 'EMULATOR':
            result, step = 'IGNORED (emulator)', c['step']
        else:
            result, step = c['status'], c['step']
        scenario = f"{d['scenario']} (seed {d.get('scenario_seed', '?')})" if d.get('scenario') else '-'
        lines.append(f"| {c['name']} | {config_label(d)} | {result} | {classify(c)} | {c['attempts']} | {c['seconds']} s | "
                     f"{step} | {c['mode']} | {scenario} |")
    lines += sentry_markdown(shards, run)
    lines += matrix_markdown(shards)
    conv = [s for s in shards if s['case'].get('turns')]
    if conv:
        width = max([5] + [len(s['case']['turns']) for s in conv])  # the conversation case has five turns
        lines += ['', '#### Conversation turns (reply seconds, attempt that decided the case)', '',
                  '| Case | Configuration | Attempt | Turns passed | ' + ' | '.join(f'T{i}' for i in range(1, width + 1)) + ' |',
                  '| --- | --- | --- | --- | ' + ' | '.join('---' for _ in range(width)) + ' |']
        for s in conv:
            c = s['case']
            cells = [_turn_cell(t) for t in c['turns']] + ['-'] * (width - len(c['turns']))
            ok_turns = sum(t['status'] == 'ok' for t in c['turns'])
            lines.append(f"| {c['name']} | {config_label(s['device'])} | {c['attempts']} | {ok_turns}/{width} | "
                         + ' | '.join(cells) + ' |')
    lines += ['', '#### Devices', '',
              '| Case | Configuration | Emulator | Android API | System image | Profile | Screen | AVD RAM / cores | Device locale '
              '| ABI | Runner | CPU / RAM | KVM | Boot | Ping | Job time |',
              '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for s in shards:
        d = s['device']
        g = lambda k: d.get(k, '?')
        api = f"{g('api_level')} (Android {g('android_release')})"
        runner = f"{g('runner_os')} {g('runner_image')}"
        lines.append(f"| {s['case']['name']} | {config_label(d)} | {g('avd')} | {api} | {g('system_image')} | {g('profile')} | "
                     f"{g('screen')} | {g('avd_ram_mb')} MB / {g('avd_cores')} | {g('device_locale')} | {g('abi')} | "
                     f"{runner} | {g('cpus')} vCPU / {g('ram_gb')} GB | {g('kvm')} | {g('boot_s')} s | "
                     f"{g('network')}, DNS {g('dns')} ({g('network_wait_s')} s) | {g('job_s')} s |")
    return '\n'.join(lines) + '\n\n'


def junit_xml(shards):
    commits = sorted({s['device'].get('source_commit', '') for s in shards} - {''})
    failures = sum(classify(s['case']) == 'TEST' for s in shards)
    errors = sum(classify(s['case']) in ('INFRA', 'MISSING') for s in shards)
    skipped = sum(classify(s['case']) == IGNORED for s in shards)
    total = sum(s['case']['seconds'] for s in shards)
    n = len(shards)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuites name="android-detox" tests="{n}" failures="{failures}" errors="{errors}" skipped="{skipped}" time="{total}">',
           f'  <testsuite name="android-detox" tests="{n}" failures="{failures}" errors="{errors}" skipped="{skipped}" time="{total}">',
           '    <properties>',
           f'      <property name="source_commit" value={quoteattr(",".join(short_sha(c) for c in commits) or "unknown")}/>',
           '    </properties>']
    for s in shards:
        c, d = s['case'], s['device']
        attrs = f'classname="android-detox" name={quoteattr(s.get("shard", c["name"]))} time="{c["seconds"]}"'
        detail = (f'class={classify(c)} attempts={c["attempts"]} mode={c["mode"]} step={c["step"]} avd={d.get("avd", "?")} '
                  f'api={d.get("api_level", "?")} abi={d.get("abi", "?")} kvm={d.get("kvm", "?")} boot_s={d.get("boot_s", "?")} '
                  f'network={d.get("network", "?")} dns={d.get("dns", "?")}')
        for key in ('config', 'tier', 'locale', 'device_locale', 'scenario', 'scenario_seed', 'reply_script'):
            if d.get(key):
                detail += f' {key}={d[key]}'
        if c.get('turns'):
            detail += ' turns=' + ','.join(f"{t['status']}:{t['seconds']}" for t in c['turns'])
        if c['status'] == 'PASS':
            out.append(f'    <testcase {attrs}><system-out>{detail}</system-out></testcase>')
        elif c['status'] == 'MISSING':
            out.append(f'    <testcase {attrs}><error message="case file missing">{detail}</error></testcase>')
        elif c['status'] == 'EMULATOR':
            msg = quoteattr(f"ignored: {c['step']} ({emu_reason(c['step'])})")
            out.append(f'    <testcase {attrs}><skipped message={msg}/><system-out>{detail}</system-out></testcase>')
        elif c['status'] == 'NO-RESULT':
            out.append(f'    <testcase {attrs}><error message="infra: shard reported no result">{detail}</error></testcase>')
        elif c['status'] == 'INFRA':
            out.append(f'    <testcase {attrs}><error message={quoteattr("infra: " + c["step"])}>{detail}</error></testcase>')
        else:
            out.append(f'    <testcase {attrs}><failure message={quoteattr("failed at " + c["step"])}>{detail}</failure></testcase>')
    out += ['  </testsuite>', '</testsuites>']
    return '\n'.join(out) + '\n'


def report_json(shards, trigger, run, seed=''):
    """Neutral machine-readable copy of the summary, read back by the dashboard."""
    ok, _ = verdict(shards)
    commits = sorted({s['device'].get('source_commit', '') for s in shards} - {''})
    started, total = _run_window(shards)
    passed, judged, ignored = pass_rate(shards)
    return {
        'schema': 3,
        'passed': passed,
        'judged': judged,
        'ignored': ignored,
        'run': run,
        'trigger': _clean(trigger, r'[a-z_]{1,40}', 'unknown'),
        'ok': ok,
        'seed': _clean(seed, r'[0-9]{1,7}', ''),
        'source': ','.join(short_sha(c) for c in commits) or 'unknown',
        'source_label': ','.join(sorted({s['device'].get('source_label', '') for s in shards} - {''})) or 'unknown',
        'started': started,
        'total_s': total,
        'cases': [dict(s['case'], cls=classify(s['case']), shard=s.get('shard', s['case']['name']),
                       device={k: v for k, v in s['device'].items() if k not in ('source_commit', 'case')},
                       **({'sentry': sentry_hint(s['device'], run, s.get('shard'))} if classify(s['case']) != 'PASS'
                          and sentry_hint(s['device'], run, s.get('shard')) else {}))
                  for s in shards],
    }


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--shards', required=True, help='folder with one detox-shard-<shard id> folder per shard')
    p.add_argument('--expected', required=True, help='space-separated expected shard ids (<case>--<config> or <case>)')
    p.add_argument('--trigger', default='')
    p.add_argument('--seed', default='', help='run scenario seed')
    p.add_argument('--infra-stage', default='', help='shared stage that failed before the shards (e.g. build)')
    p.add_argument('--summary', required=True)
    p.add_argument('--junit', required=True)
    p.add_argument('--json', help='optional neutral JSON report for the dashboard')
    p.add_argument('--run', default='', help='Actions run id')
    a = p.parse_args(argv)
    expected = [n for n in a.expected.split() if re.fullmatch(SHARD_RE, n)]
    shards = load_shards(a.shards, expected, a.infra_stage)
    run_id = int(a.run) if re.fullmatch(r'[0-9]{1,15}', a.run or '') else 0
    with open(a.summary, 'a', encoding='utf-8') as f:
        f.write(summary_markdown(shards, a.trigger, a.seed, run_id))
    with open(a.junit, 'w', encoding='utf-8') as f:
        f.write(junit_xml(shards))
    if a.json:
        with open(a.json, 'w', encoding='utf-8') as f:
            json.dump(report_json(shards, a.trigger, run_id, a.seed), f, indent=1, sort_keys=True)
    ok, problems = verdict(shards)
    for prob in problems:
        print(f'::error title=Android Detox::{prob}')
    return 0 if ok and shards else 1


if __name__ == '__main__':
    sys.exit(main())
