"""Neutral public report for the private Android Detox run.

Reads the tab-separated results the case runner writes (one line per case:
name, status, attempts, seconds, step, mode) and renders a GitHub job summary
table and a JUnit XML file. Only neutral data is accepted: lower-case case
names, PASS/FAIL/MISSING, integers, ck-NN step labels and guest/account modes.
Anything else is replaced, so app text cannot reach a public report.
"""
import argparse
import re
import sys
from xml.sax.saxutils import quoteattr

STATUSES = {'PASS', 'FAIL', 'MISSING'}
MODES = {'guest', 'account', '-'}


def _clean(value, pattern, fallback):
    return value if re.fullmatch(pattern, value or '') else fallback


def parse_results(text):
    cases = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = (line.split('\t') + [''] * 6)[:6]
        name, status, attempts, seconds, step, mode = parts
        cases.append({
            'name': _clean(name, r'[a-z][a-z-]{0,39}', 'invalid-case'),
            'status': status if status in STATUSES else 'FAIL',
            'attempts': int(_clean(attempts, r'[0-9]{1,2}', '0')),
            'seconds': int(_clean(seconds, r'[0-9]{1,6}', '0')),
            'step': _clean(step, r'ck-[0-9]{1,3}|unlabeled|-', '-'),
            'mode': mode if mode in MODES else '-',
        })
    return cases


def short_sha(commit):
    return commit[:8] if re.fullmatch(r'[0-9a-f]{40}', commit or '') else 'unknown'


def summary_markdown(cases, commit, trigger, ref_label):
    trigger = _clean(trigger, r'[a-z_]{1,40}', 'unknown')
    ref_label = _clean(ref_label, r'[A-Za-z0-9._/-]{1,60}', 'unknown')
    lines = ['### Android Detox results', '',
             f'koitomo-mobile `{short_sha(commit)}` ({ref_label}) · trigger: {trigger}', '']
    if not cases:
        lines += ['**No case results:** the run stopped before the cases ran (see the failed step).', '']
        return '\n'.join(lines) + '\n'
    lines += ['| Case | Result | Attempts | Duration | Failing step | Mode |',
              '| --- | --- | --- | --- | --- | --- |']
    for c in cases:
        if c['status'] == 'PASS':
            result = 'PASS' if c['attempts'] <= 1 else 'PASS (retried)'
            step = f"{c['step']} (earlier attempt)" if c['attempts'] > 1 and c['step'] != '-' else '-'
        else:
            result = c['status']
            step = c['step']
        lines.append(f"| {c['name']} | {result} | {c['attempts']} | {c['seconds']} s | {step} | {c['mode']} |")
    passed = sum(c['status'] == 'PASS' for c in cases)
    lines += ['', f'**{passed}/{len(cases)} passed.**', '']
    return '\n'.join(lines) + '\n'


def junit_xml(cases, commit):
    sha = short_sha(commit)
    failures = sum(c['status'] == 'FAIL' for c in cases)
    errors = sum(c['status'] == 'MISSING' for c in cases)
    if not cases:
        errors = 1
    total = sum(c['seconds'] for c in cases)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuites name="android-detox" tests="{max(len(cases), 1)}" failures="{failures}" errors="{errors}" time="{total}">',
           f'  <testsuite name="android-detox" tests="{max(len(cases), 1)}" failures="{failures}" errors="{errors}" time="{total}">',
           '    <properties>',
           f'      <property name="source_commit" value={quoteattr(sha)}/>',
           '    </properties>']
    if not cases:
        out.append('    <testcase classname="android-detox" name="setup" time="0"><error message="run stopped before the cases ran"/></testcase>')
    for c in cases:
        attrs = f'classname="android-detox" name={quoteattr(c["name"])} time="{c["seconds"]}"'
        detail = f'attempts={c["attempts"]} mode={c["mode"]} step={c["step"]}'
        if c['status'] == 'PASS':
            out.append(f'    <testcase {attrs}><system-out>{detail}</system-out></testcase>')
        elif c['status'] == 'MISSING':
            out.append(f'    <testcase {attrs}><error message="case file missing"/></testcase>')
        else:
            out.append(f'    <testcase {attrs}><failure message={quoteattr("failed at " + c["step"])}>{detail}</failure></testcase>')
    out += ['  </testsuite>', '</testsuites>']
    return '\n'.join(out) + '\n'


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--results', required=True)
    p.add_argument('--commit', default='')
    p.add_argument('--trigger', default='')
    p.add_argument('--ref-label', default='')
    p.add_argument('--summary', required=True)
    p.add_argument('--junit', required=True)
    a = p.parse_args(argv)
    try:
        with open(a.results, encoding='utf-8') as f:
            text = f.read()
    except FileNotFoundError:
        text = ''
    cases = parse_results(text)
    with open(a.summary, 'a', encoding='utf-8') as f:
        f.write(summary_markdown(cases, a.commit, a.trigger, a.ref_label))
    with open(a.junit, 'w', encoding='utf-8') as f:
        f.write(junit_xml(cases, a.commit))
    return 0


if __name__ == '__main__':
    sys.exit(main())
