"""Neutral public report for the private Android Detox run.

Each matrix shard (one case on its own emulator) uploads a folder with:
  results.tsv  one line: name, status, attempts, seconds, step, mode
  device.env   key=value device and runner facts
The report job reads every expected shard back by name and fails closed: a missing shard, a
non-PASS case or shards that tested different commits fail the run. Only neutral values are
accepted (lower-case case names, PASS/FAIL/MISSING, integers, ck-NN labels, guest/account and
whitelisted device keys); anything else is replaced so app text cannot reach a public report.
"""
import argparse
import os
import re
import sys
from xml.sax.saxutils import quoteattr

STATUSES = {'PASS', 'FAIL', 'MISSING', 'NO-RESULT'}
MODES = {'guest', 'account', '-'}
CASE_RE = r'[a-z][a-z-]{0,39}'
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
    'network_wait_s': r'[0-9]{1,6}',
    'job_start': r'[0-9]{1,12}',
    'job_s': r'[0-9]{1,6}',
}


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
            'step': _clean(step, r'ck-[0-9]{1,3}|unlabeled|-', '-'),
            'mode': mode if mode in MODES else '-',
        })
    return cases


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


def load_shards(root, expected):
    """One entry per expected case, read back by name; missing data fails closed."""
    shards = []
    for name in expected:
        folder = os.path.join(root, f'detox-shard-{name}')
        results = [c for c in parse_results(_read(os.path.join(folder, 'results.tsv'))) if c['name'] == name]
        device = parse_device(_read(os.path.join(folder, 'device.env')))
        case = results[0] if results else {'name': name, 'status': 'NO-RESULT', 'attempts': 0, 'seconds': 0,
                                          'step': '-', 'mode': '-'}
        shards.append({'case': case, 'device': device})
    return shards


def short_sha(commit):
    return commit[:8] if re.fullmatch(r'[0-9a-f]{40}', commit or '') else 'unknown'


def _int(d, key):
    return int(d.get(key, '0') or 0)


def verdict(shards):
    """(ok, problems): ok only when every case passed and all shards tested one commit."""
    problems = []
    for s in shards:
        if s['case']['status'] != 'PASS':
            problems.append(f"{s['case']['name']}: {s['case']['status']}")
    commits = {s['device'].get('source_commit') for s in shards if s['device'].get('source_commit')}
    if len(commits) > 1:
        problems.append('shards tested different commits: ' + ', '.join(sorted(short_sha(c) for c in commits)))
    if shards and not commits:
        problems.append('source commit unknown')
    return not problems, problems


def summary_markdown(shards, trigger):
    trigger = _clean(trigger, r'[a-z_]{1,40}', 'unknown')
    commits = sorted({s['device'].get('source_commit', '') for s in shards} - {''})
    labels = sorted({s['device'].get('source_label', '') for s in shards} - {''})
    starts = [_int(s['device'], 'job_start') for s in shards if _int(s['device'], 'job_start')]
    ends = [_int(s['device'], 'job_start') + _int(s['device'], 'job_s') for s in shards if _int(s['device'], 'job_start')]
    total = (max(ends) - min(starts)) if starts else 0
    ok, problems = verdict(shards)
    passed = sum(s['case']['status'] == 'PASS' for s in shards)
    lines = ['### Android Detox results', '',
             f"**{'PASS' if ok else 'FAIL'}: {passed}/{len(shards)} cases passed** · koitomo-mobile "
             + ', '.join(f'`{short_sha(c)}`' for c in commits or ['']) + f" ({', '.join(labels) or 'unknown'})"
             + f' · trigger: {trigger} · total run time: {total} s', '']
    for p in problems:
        lines.append(f'- {p}')
    if problems:
        lines.append('')
    lines += ['| Case | Result | Attempts | Duration | Failing step | Mode |',
              '| --- | --- | --- | --- | --- | --- |']
    for s in shards:
        c = s['case']
        if c['status'] == 'PASS':
            result = 'PASS' if c['attempts'] <= 1 else 'PASS (retried)'
            step = f"{c['step']} (earlier attempt)" if c['attempts'] > 1 and c['step'] != '-' else '-'
        else:
            result, step = c['status'], c['step']
        lines.append(f"| {c['name']} | {result} | {c['attempts']} | {c['seconds']} s | {step} | {c['mode']} |")
    lines += ['', '#### Devices', '',
              '| Case | Emulator | Android API | System image | Profile | ABI | Runner | CPU / RAM | KVM | Boot | Ping | Job time |',
              '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for s in shards:
        d = s['device']
        g = lambda k: d.get(k, '?')
        api = f"{g('api_level')} (Android {g('android_release')})"
        runner = f"{g('runner_os')} {g('runner_image')}"
        lines.append(f"| {s['case']['name']} | {g('avd')} | {api} | {g('system_image')} | {g('profile')} | {g('abi')} | "
                     f"{runner} | {g('cpus')} vCPU / {g('ram_gb')} GB | {g('kvm')} | {g('boot_s')} s | "
                     f"{g('network')}, DNS {g('dns')} ({g('network_wait_s')} s) | {g('job_s')} s |")
    return '\n'.join(lines) + '\n\n'


def junit_xml(shards):
    commits = sorted({s['device'].get('source_commit', '') for s in shards} - {''})
    failures = sum(s['case']['status'] == 'FAIL' for s in shards)
    errors = sum(s['case']['status'] in ('MISSING', 'NO-RESULT') for s in shards)
    total = sum(s['case']['seconds'] for s in shards)
    n = len(shards)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuites name="android-detox" tests="{n}" failures="{failures}" errors="{errors}" time="{total}">',
           f'  <testsuite name="android-detox" tests="{n}" failures="{failures}" errors="{errors}" time="{total}">',
           '    <properties>',
           f'      <property name="source_commit" value={quoteattr(",".join(short_sha(c) for c in commits) or "unknown")}/>',
           '    </properties>']
    for s in shards:
        c, d = s['case'], s['device']
        attrs = f'classname="android-detox" name={quoteattr(c["name"])} time="{c["seconds"]}"'
        detail = (f'attempts={c["attempts"]} mode={c["mode"]} step={c["step"]} avd={d.get("avd", "?")} '
                  f'api={d.get("api_level", "?")} abi={d.get("abi", "?")} kvm={d.get("kvm", "?")} boot_s={d.get("boot_s", "?")} '
                  f'network={d.get("network", "?")} dns={d.get("dns", "?")}')
        if c['status'] == 'PASS':
            out.append(f'    <testcase {attrs}><system-out>{detail}</system-out></testcase>')
        elif c['status'] == 'MISSING':
            out.append(f'    <testcase {attrs}><error message="case file missing">{detail}</error></testcase>')
        elif c['status'] == 'NO-RESULT':
            out.append(f'    <testcase {attrs}><error message="shard reported no result">{detail}</error></testcase>')
        else:
            out.append(f'    <testcase {attrs}><failure message={quoteattr("failed at " + c["step"])}>{detail}</failure></testcase>')
    out += ['  </testsuite>', '</testsuites>']
    return '\n'.join(out) + '\n'


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--shards', required=True, help='folder with one detox-shard-<case> folder per case')
    p.add_argument('--expected', required=True, help='space-separated expected case names')
    p.add_argument('--trigger', default='')
    p.add_argument('--summary', required=True)
    p.add_argument('--junit', required=True)
    a = p.parse_args(argv)
    expected = [n for n in a.expected.split() if re.fullmatch(CASE_RE, n)]
    shards = load_shards(a.shards, expected)
    with open(a.summary, 'a', encoding='utf-8') as f:
        f.write(summary_markdown(shards, a.trigger))
    with open(a.junit, 'w', encoding='utf-8') as f:
        f.write(junit_xml(shards))
    ok, problems = verdict(shards)
    for prob in problems:
        print(f'::error title=Android Detox::{prob}')
    return 0 if ok and shards else 1


if __name__ == '__main__':
    sys.exit(main())
