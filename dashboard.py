"""Pit-wall dashboard for the private Android (and iOS Simulator) Detox runs, rebuilt on every run.

Stateless: it lists the last N completed `Private Android Detox` runs, reads back each run's
neutral public result (`detox-android-report` JSON, or the older `detox-android-junit` XML) and
renders one static page. Only values that pass the same whitelist as the public report are kept
(case names, shard ids, PASS/FAIL/INFRA/EMULATOR, attempts, seconds, ck-NN, infra-<stage> or emu-<reason> steps, guest/account,
emulator and configuration facts (API, tier, locale, neutral scenario id and seed), 8-character source SHA, run id/time/trigger). No selectors, URLs other than the
run links on github.com, tokens, screenshots or app logs ever reach the page.

iOS: the last `Private iOS Detox` runs with a `detox-ios-report` JSON (same case fields, plus the
simulator facts in IOS_KEYS) are shown in their own panel below the Android cockpit.

  python3 dashboard.py fetch --repo owner/name --out runs [--limit 30]   (needs gh + GH_TOKEN)
  python3 dashboard.py build --runs runs --out site --repo owner/name [--nightly on|off]
"""
import argparse
import html
import json
import math
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from detox_matrix import ANDROID, APIS, MATRIX_CASES, configs
from detox_report import (CASE_RE, DEVICE_KEYS, JUDGED, MODES, SHARD_RE, STEP_RE, TIERS, TURN_STATUSES, classify, config_label,
                          emu_reason, sentry_hint, shard_case, window_text)

WORKFLOW = 'detox-android.yml'
IOS_WORKFLOW = 'detox-ios.yml'
NIGHTLY_TITLE = 'Nightly Android Detox'  # run-name of the nightly repository dispatch
# platform, workflow file, public result artifacts (first found wins)
SOURCES = (('android', WORKFLOW, ('detox-android-report', 'detox-android-junit')),
           ('ios', IOS_WORKFLOW, ('detox-ios-report',)))
# Neutral iOS runner facts kept from detox-ios-report.json; anything else is dropped.
IOS_KEYS = {'build_s': r'[0-9]{1,6}', 'boot_s': r'[0-9]{1,6}', 'pods_s': r'[0-9]{1,6}', 'npm_s': r'[0-9]{1,6}',
            'app_mb': r'[0-9]{1,5}', 'ccache_direct_cache_hit': r'[0-9]{1,7}', 'ccache_cache_miss': r'[0-9]{1,7}',
            'xcode': r'[0-9]{1,2}(\.[0-9]{1,2}){0,2}', 'ios': r'[0-9]{1,2}(\.[0-9]{1,2}){0,2}',
            'simulator': r'iPhone [0-9]{1,2}( Pro)?', 'sentry': r'on|off'}
REPO_RE = r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}'
TRIGGERS = r'schedule|repository_dispatch|workflow_dispatch|push'
CONCLUSIONS = r'success|failure|cancelled|timed_out|startup_failure|neutral|action_required|stale'
CLASSES = ('PASS', 'FLAKY', 'TEST', 'INFRA', 'EMULATOR', 'MISSING', 'CANCELLED')


def _ok(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _int(value, hi=10 ** 7):
    try:
        v = int(value)
    except (TypeError, ValueError):
        return 0
    return v if 0 <= v < hi else 0


def clean_device(d):
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if k in DEVICE_KEYS and k not in ('source_commit', 'case')
            and _ok(v, DEVICE_KEYS[k])}


def clean_case(c):
    if not isinstance(c, dict) or not _ok(c.get('name'), CASE_RE):
        return None
    status = c.get('status') if c.get('status') in ('PASS', 'FAIL', 'INFRA', 'EMULATOR', 'MISSING', 'NO-RESULT') else 'FAIL'
    case = {'name': c['name'], 'status': status, 'attempts': _int(c.get('attempts'), 100),
            'seconds': _int(c.get('seconds')), 'step': c.get('step') if _ok(c.get('step'), STEP_RE) else '-',
            'mode': c.get('mode') if c.get('mode') in MODES else '-'}
    case['cls'] = classify(case)
    case['shard'] = c['shard'] if _ok(c.get('shard'), SHARD_RE) and shard_case(c['shard']) == c['name'] else c['name']
    case['device'] = clean_device(c.get('device'))
    case['label'] = case['name'] + (f" · {config_label(case['device'])}" if case['device'].get('config') else '')
    turns = clean_turns(c.get('turns'))
    if turns:
        case['turns'] = turns
    return case


def clean_turns(turns):
    out = []
    for t in turns if isinstance(turns, list) else []:
        if isinstance(t, dict) and t.get('status') in TURN_STATUSES and 1 <= _int(t.get('n'), 10) <= 9:
            out.append({'n': _int(t['n'], 10), 'status': t['status'], 'seconds': _int(t.get('seconds'), 10000)})
    return sorted(out, key=lambda t: t['n'])


def clean_ios(d):
    if not isinstance(d, dict):
        return {}
    return {k: str(v) for k, v in d.items() if k in IOS_KEYS and _ok(str(v), IOS_KEYS[k])}


def parse_report_json(text):
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get('cases'), list):
        return None
    cases = [c for c in (clean_case(x) for x in data['cases']) if c]
    return {'source': data.get('source') if _ok(data.get('source'), r'[0-9a-f]{8}(,[0-9a-f]{8}){0,3}|unknown') else 'unknown',
            'source_label': data.get('source_label') if _ok(data.get('source_label'), r'UAT|pinned|UAT,pinned|unknown') else 'unknown',
            'seed': data.get('seed') if _ok(data.get('seed'), r'[0-9]{1,7}') else '',
            'total_s': _int(data.get('total_s')), 'cases': cases, 'ios': clean_ios(data.get('ios'))}


def parse_junit(text):
    """Older runs only have JUnit: rebuild the same neutral fields from its detail line."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    source = 'unknown'
    for prop in root.iter('property'):
        if prop.get('name') == 'source_commit' and _ok(prop.get('value'), r'[0-9a-f]{8}(,[0-9a-f]{8}){0,3}'):
            source = prop.get('value')
    cases = []
    for tc in root.iter('testcase'):
        child = next(iter(tc), None)
        detail = dict(re.findall(r'([a-z_]+)=(\S+)', (child.text or '') if child is not None else ''))
        msg = (child.get('message') or '') if child is not None else ''
        if child is None or child.tag == 'system-out':
            status = 'PASS'
        elif child.tag == 'failure':
            status = 'FAIL'
        elif child.tag == 'skipped':
            status = 'EMULATOR'
        elif 'missing' in msg:
            status = 'MISSING'
        else:
            status = 'INFRA'
        device = {'avd': detail.get('avd'), 'api_level': detail.get('api'), 'abi': detail.get('abi'),
                  'kvm': detail.get('kvm'), 'boot_s': detail.get('boot_s'), 'network': detail.get('network'),
                  'dns': detail.get('dns')}
        device.update({k: detail.get(k) for k in ('config', 'tier', 'locale', 'device_locale', 'scenario', 'scenario_seed', 'reply_script')})
        turns = [{'n': i + 1, 'status': st, 'seconds': sec} for i, (st, sec) in
                 enumerate(re.findall(r'([a-z-]+):([0-9]+)', detail.get('turns', '')))]
        shard = tc.get('name') or ''
        case = clean_case({'name': shard_case(shard), 'shard': shard, 'status': status, 'attempts': detail.get('attempts'),
                           'seconds': (tc.get('time') or '0').split('.')[0], 'step': detail.get('step'),
                           'mode': detail.get('mode'), 'device': {k: v for k, v in device.items() if v},
                           'turns': turns})
        if case:
            cases.append(case)
    return {'source': source, 'source_label': 'unknown', 'seed': '', 'total_s': 0, 'cases': cases}


def clean_meta(m):
    if not isinstance(m, dict):
        return None
    run_id = _int(m.get('id'), 10 ** 15)
    created = m.get('created_at') if _ok(m.get('created_at'), r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ') else ''
    if not run_id or not created:
        return None
    return {'id': run_id, 'created_at': created,
            'event': m.get('event') if _ok(m.get('event'), TRIGGERS) else 'unknown',
            'conclusion': m.get('conclusion') if _ok(m.get('conclusion'), CONCLUSIONS) else 'unknown',
            'branch': m.get('head_branch') if _ok(m.get('head_branch'), r'[A-Za-z0-9_./-]{1,80}') else '?',
            'duration_s': _int(m.get('duration_s')),
            'platform': m.get('platform') if m.get('platform') in ('android', 'ios') else 'android'}


def load_runs(root):
    runs = []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        folder = os.path.join(root, name)
        try:
            meta = clean_meta(json.load(open(os.path.join(folder, 'meta.json'), encoding='utf-8')))
        except (OSError, ValueError):
            continue
        if not meta:
            continue
        result = None
        files = ((('detox-ios-report.json', parse_report_json),) if meta['platform'] == 'ios' else
                 (('detox-android-report.json', parse_report_json), ('detox-android-junit.xml', parse_junit)))
        for fname, parser in files:
            path = os.path.join(folder, fname)
            if os.path.isfile(path):
                result = parser(open(path, encoding='utf-8').read(1 << 20))
                if result:
                    break
        meta.update(result or {'source': 'unknown', 'source_label': 'unknown', 'seed': '', 'total_s': 0, 'cases': []})
        if not meta['total_s']:
            meta['total_s'] = meta['duration_s']
        if meta['conclusion'] == 'cancelled':
            # A cancelled run leaves shards without a result: that is neither a test nor a runner verdict.
            for c in meta['cases']:
                if c['cls'] == 'INFRA' and c['step'] == '-':
                    c['cls'] = 'CANCELLED'
        if meta['platform'] == 'ios' and not meta['cases']:
            continue  # iOS runs from before the public report, or stopped before any case
        if not meta['cases'] and meta['conclusion'] == 'success':
            continue  # older runs from before the public report: nothing to show
        runs.append(meta)
    runs.sort(key=lambda r: r['created_at'], reverse=True)
    return runs


def stats(runs):
    """Per shard (case on one configuration; just the case for runs from before the matrix)."""
    names = []
    for r in runs:
        for c in r['cases']:
            if c['shard'] not in names:
                names.append(c['shard'])
    per_case = {}
    for n in names:
        seen = [c for r in runs for c in r['cases'] if c['shard'] == n]
        counts = {k: sum(c['cls'] == k for c in seen) for k in CLASSES}
        judged = sum(counts[k] for k in JUDGED)
        per_case[n] = {'runs': len(seen), 'label': seen[0]['label'], **counts,
                       'pass_rate': round(100 * (counts['PASS'] + counts['FLAKY']) / judged) if judged else None,
                       'median_s': sorted(c['seconds'] for c in seen if c['cls'] in ('PASS', 'FLAKY'))[
                           len([c for c in seen if c['cls'] in ('PASS', 'FLAKY')]) // 2] if any(
                           c['cls'] in ('PASS', 'FLAKY') for c in seen) else None,
                       'steps': sorted({c['step'] for c in seen if c['cls'] == 'TEST' and c['step'] != '-'})}
    totals = {k: sum(v[k] for v in per_case.values()) for k in CLASSES}
    return names, per_case, totals


# ---------------------------------------------------------------------------------------------- page

CSS = """
:root{--bg:#0b0e13;--panel:#121722;--line:#222a38;--text:#e6ebf2;--dim:#8a96a8;--pass:#2fd27a;--flaky:#f2c14e;
--test:#ff5468;--infra:#5aa9ff;--missing:#a77bff;--emu:#7d8796;--none:#2a3242}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 ui-sans-serif,system-ui,
-apple-system,"Segoe UI",Roboto,sans-serif}a{color:inherit}main{max-width:1240px;margin:0 auto;padding:20px 16px 48px}
header{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px 20px;margin-bottom:18px}
h1{font-size:18px;letter-spacing:.08em;text-transform:uppercase;margin:0}h2{font-size:12px;letter-spacing:.12em;
text-transform:uppercase;color:var(--dim);margin:28px 0 10px}.muted{color:var(--dim)}.mono{font-family:ui-monospace,
SFMono-Regular,Menlo,monospace;font-variant-numeric:tabular-nums}
.strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font:600 26px/1.1 ui-monospace,Menlo,monospace}.kpi span{color:var(--dim);font-size:12px}
.hero{display:flex;flex-wrap:wrap;align-items:center;gap:14px;background:var(--panel);border:1px solid var(--line);
border-left:6px solid var(--c);border-radius:10px;padding:14px 16px;margin-bottom:12px}
.hero .big{font:700 22px ui-monospace,Menlo,monospace;color:var(--c)}
.cases{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.case{background:var(--panel);border:1px solid var(--line);border-top:4px solid var(--c);border-radius:10px;padding:12px 14px}
.case .n{font-weight:600;font-size:15px}.case .s{font:700 18px ui-monospace,Menlo,monospace;color:var(--c)}
.case dl{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin:8px 0 0;font-size:12px}.case dt{color:var(--dim)}
.case dd{margin:0;font-family:ui-monospace,Menlo,monospace}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}th{color:var(--dim);
font-weight:500;font-size:12px}td.num{text-align:right;font-family:ui-monospace,Menlo,monospace}
.scroll{overflow-x:auto;border-radius:10px}
.grid td.cell{padding:3px}.cell a{display:block;min-width:26px;height:22px;border-radius:4px;background:var(--c);
text-decoration:none;font:600 10px/22px ui-monospace,Menlo,monospace;text-align:center;color:#0b0e13}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font:600 11px ui-monospace,Menlo,monospace;
background:var(--c);color:#0b0e13}.legend{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}
.bar{display:flex;height:8px;border-radius:4px;overflow:hidden;background:var(--none);min-width:120px}
.bar i{display:block;height:100%}
.c-PASS{--c:var(--pass)}.c-FLAKY{--c:var(--flaky)}.c-TEST{--c:var(--test)}.c-INFRA{--c:var(--infra)}
.c-MISSING{--c:var(--missing)}.c-EMULATOR{--c:var(--emu)}.c-NONE,.c-CANCELLED{--c:var(--none)}.c-CANCELLED a,.c-CANCELLED.pill{color:var(--dim)}.btn{display:inline-block;padding:6px 12px;border:1px solid var(--line);
border-radius:8px;text-decoration:none;background:#182033}.btn:hover{border-color:var(--dim)}
footer{margin-top:28px;color:var(--dim);font-size:12px}
"""

SHORT = {'PASS': 'PASS', 'FLAKY': 'RETRIED', 'TEST': 'FAIL', 'INFRA': 'INFRA', 'EMULATOR': 'IGNORED', 'MISSING': 'MISSING',
         'CANCELLED': 'CANCELLED'}
LABEL = {'PASS': 'PASS', 'FLAKY': 'PASS (retried)', 'TEST': 'TEST FAIL', 'INFRA': 'INFRA', 'EMULATOR': 'IGNORED (emulator)',
         'MISSING': 'MISSING', 'CANCELLED': 'CANCELLED', 'NONE': 'NO DATA'}
STEP_CLASSES = ('TEST', 'INFRA', 'EMULATOR', 'MISSING')  # classes whose step is shown next to the label


def _e(v):
    return html.escape(str(v), quote=True)


def _run_url(repo, run_id):
    return f'https://github.com/{repo}/actions/runs/{run_id}'


def _dur(s):
    return f'{s // 60}m{s % 60:02d}s' if s else '–'


def run_class(run):
    """Worst class of the run; EMULATOR (ignored) shards do not count unless every shard was ignored."""
    classes = [c['cls'] for c in run['cases']]
    if not classes:
        return 'CANCELLED' if run['conclusion'] == 'cancelled' else 'INFRA'
    for k in ('TEST', 'MISSING', 'INFRA', 'CANCELLED', 'FLAKY'):
        if k in classes:
            return k
    return 'EMULATOR' if all(k == 'EMULATOR' for k in classes) else 'PASS'


def run_rate(run):
    """(passed, judged, ignored) of one run: pass rate = passed / judged, EMULATOR excluded."""
    passed = sum(c['cls'] in ('PASS', 'FLAKY') for c in run['cases'])
    return passed, sum(c['cls'] in JUDGED for c in run['cases']), sum(c['cls'] == 'EMULATOR' for c in run['cases'])


def _rate_txt(passed, judged):
    return f'{round(100 * passed / judged)}%' if judged else '–'


def _sentry_row(case, run_id):
    """For a shard that did not pass first time: its UTC window and a Sentry search of neutral tags."""
    hint = sentry_hint(case['device'], run_id, case.get('shard')) if case['cls'] not in ('PASS', 'CANCELLED') else None
    if not hint or case['device'].get('sentry') in ('off-dsn', 'off-env'):
        return ''
    return (f'<dt>sentry</dt><dd>{_e(window_text(hint))} UTC · '
            f'<code class="mono" title="Sentry search for this shard">{_e(hint["query"])}</code></dd>')


def render_detail(runs, repo, nightly, generated):
    """The full tables behind the cockpit (opened from its DATA switch): per shard, history, runs."""
    names, per_case, totals = stats(runs)
    out = ['<header><h1>Android Detox · Data</h1>',
           f'<span class="muted">last {len(runs)} runs · generated {_e(generated)} UTC · nightly '
           f'<b>{_e(nightly)}</b></span>',
           f'<a class="btn" href="https://github.com/{_e(repo)}/actions/workflows/{WORKFLOW}">All runs ↗</a></header>']
    if runs:
        last = runs[0]
        rc = run_class(last)
        passed, judged, ignored = run_rate(last)
        out.append(f'<div class="hero c-{rc}"><span class="big">{_e(LABEL.get(rc, "NO DATA"))}</span>'
                   f'<span class="mono">{passed}/{judged} judged · {_rate_txt(passed, judged)} · {ignored} ignored</span>'
                   f'<span class="muted">run <span class="mono">#{last["id"]}</span> · {_e(last["event"])} · '
                   f'{_e(last["created_at"].replace("T", " ")[:16])} UTC · source <span class="mono">{_e(last["source"])}</span> '
                   f'({_e(last["source_label"])}) · {_dur(last["total_s"])}</span>'
                   f'<a class="btn" href="{_run_url(repo, last["id"])}">Open run ↗</a></div>')
        out.append('<div class="cases">')
        for c in last['cases']:
            d = c['device']
            out.append(f'<div class="case c-{c["cls"]}"><div class="n">{_e(c["label"])}</div>'
                       f'<div class="s">{_e(LABEL[c["cls"]])}</div><dl>'
                       f'<dt>attempts</dt><dd>{c["attempts"]}</dd><dt>time</dt><dd>{_dur(c["seconds"])}</dd>'
                       f'<dt>step</dt><dd>{_e(c["step"])}'
                       + (f' · {_e(emu_reason(c["step"]))}' if c['cls'] == 'EMULATOR' else '')
                       + f'</dd><dt>mode</dt><dd>{_e(c["mode"])}</dd>'
                       f'<dt>emulator</dt><dd>API {_e(d.get("api_level", "?"))} · {_e(d.get("abi", "?"))} · '
                       f'{_e(d.get("profile", "?"))}</dd>'
                       + (f'<dt>locale</dt><dd>{_e(d.get("device_locale", "?"))} · {_e(d.get("scenario", "-"))}</dd>'
                          if d.get('config') else '')
                       + f'<dt>boot / net</dt><dd>{_e(d.get("boot_s", "?"))} s · '
                       f'ping {_e(d.get("network", "?"))} · dns {_e(d.get("dns", "?"))}</dd>'
                       + (f'<dt>turns</dt><dd>{sum(t["status"] == "ok" for t in c["turns"])}/5 · '
                          + ' '.join(f'{t["seconds"]}s' if t['status'] == 'ok' else t['status'] for t in c['turns'])
                          + '</dd>' if c.get('turns') else '') + _sentry_row(c, last['id']) + '</dl></div>')
        out.append('</div>')
    judged = sum(totals[k] for k in JUDGED)
    out.append('<h2>Window totals</h2><div class="strip">')
    for label, val, cls in (('cases passed', _rate_txt(totals['PASS'] + totals['FLAKY'], judged), 'PASS'),
                            ('test failures', totals['TEST'], 'TEST'), ('infra losses', totals['INFRA'], 'INFRA'),
                            ('ignored (emulator)', totals['EMULATOR'], 'EMULATOR'),
                            ('passed after retry', totals['FLAKY'], 'FLAKY'),
                            ('runs green', sum(run_class(r) in ('PASS', 'FLAKY') for r in runs), 'PASS')):
        out.append(f'<div class="kpi c-{cls}"><b style="color:var(--c)">{_e(val)}</b><span>{_e(label)}</span></div>')
    out.append('</div><p class="muted">Pass rate = passed / (passed + test failures): it excludes INFRA (the runner '
               'lost the case before the test could judge it), MISSING and IGNORED (lost to the emulator or CI host, '
               'see README).</p>')
    out.append('<h2>Per case</h2><div class="scroll"><table><tr><th>Case</th><th>Pass rate</th><th></th><th>PASS</th>'
               '<th>Retried</th><th>TEST</th><th>INFRA</th><th>Ignored</th><th>Median pass time</th><th>Failing steps</th></tr>')
    for n in names:
        s = per_case[n]
        bar = ''.join(f'<i class="c-{k}" style="width:{100 * s[k] / s["runs"]:.1f}%;background:var(--c)"></i>'
                      for k in CLASSES if s[k])
        out.append(f'<tr><td>{_e(s["label"])}</td><td class="num">{_e(s["pass_rate"]) if s["pass_rate"] is not None else "–"}%</td>'
                   f'<td><div class="bar">{bar}</div></td><td class="num">{s["PASS"]}</td><td class="num">{s["FLAKY"]}</td>'
                   f'<td class="num">{s["TEST"]}</td><td class="num">{s["INFRA"]}</td><td class="num">{s["EMULATOR"]}</td>'
                   f'<td class="num">{_dur(s["median_s"]) if s["median_s"] else "–"}</td>'
                   f'<td class="mono">{_e(", ".join(s["steps"]) or "–")}</td></tr>')
    out.append('</table></div>')
    out.extend(render_matrix(runs))
    out.extend(render_turns(runs, repo))
    out.append('<h2>History (newest left)</h2><div class="legend">' + ''.join(
        f'<span class="pill c-{k}">{_e(LABEL[k])}</span>' for k in CLASSES) + '</div>')
    out.append('<div class="scroll"><table class="grid"><tr><th>Case</th>')
    for r in runs:
        out.append(f'<th class="mono" title="{_e(r["created_at"])}">{_e(r["created_at"][5:10])}<br>'
                   f'{_e(r["created_at"][11:16])}</th>')
    out.append('</tr>')
    for n in names:
        out.append(f'<tr><td>{_e(per_case[n]["label"])}</td>')
        for r in runs:
            c = next((x for x in r['cases'] if x['shard'] == n), None)
            if c:
                tip = f'{c["label"]} · {LABEL[c["cls"]]} · {c["attempts"]} attempt(s) · {_dur(c["seconds"])} · {c["step"]}'
                if c['cls'] == 'CANCELLED':
                    txt = '·'
                elif c['cls'] == 'INFRA':
                    txt = c['step'].replace('infra-', '')[:6] if c['step'] != '-' else 'infra'
                elif c['cls'] == 'EMULATOR':
                    txt = c['step'].replace('emu-', '')[:6] if c['step'] != '-' else 'emu'
                elif c['cls'] == 'TEST':
                    txt = c['step']
                else:
                    txt = c['attempts']
                out.append(f'<td class="cell c-{c["cls"]}"><a href="{_run_url(repo, r["id"])}" title="{_e(tip)}">{_e(txt)}</a></td>')
            else:
                out.append('<td class="cell c-NONE"><a title="not run">·</a></td>')
        out.append('</tr>')
    out.append('</table></div>')
    out.append('<h2>Runs</h2><div class="scroll"><table><tr><th>Run</th><th>When (UTC)</th><th>Trigger</th><th>Branch</th>'
               '<th>Source</th><th>Result</th><th>Passed / judged</th><th>Ignored</th><th>Wall time</th></tr>')
    for r in runs:
        rc = run_class(r)
        passed, judged, ignored = run_rate(r)
        label = LABEL.get(rc, 'NO DATA')
        out.append(f'<tr><td class="mono"><a href="{_run_url(repo, r["id"])}">#{r["id"]} ↗</a></td>'
                   f'<td class="mono">{_e(r["created_at"].replace("T", " ")[:16])}</td><td>{_e(r["event"])}</td>'
                   f'<td class="mono">{_e(r["branch"])}</td><td class="mono">{_e(r["source"])}</td>'
                   f'<td><span class="pill c-{rc}">{_e(label)}</span></td><td class="num">{passed}/{judged}</td><td class="num">{ignored}</td>'
                   f'<td class="num">{_dur(r["total_s"])}</td></tr>')
    out.append('</table></div>')
    if runs and runs[0]['cases']:
        out.append('<h2>Emulators (latest run)</h2><div class="scroll"><table><tr><th>Case</th><th>AVD</th><th>API</th>'
                   '<th>Image</th><th>Profile</th><th>Screen</th><th>AVD RAM / cores</th><th>Device locale</th><th>ABI</th><th>Runner</th><th>CPU / RAM</th><th>KVM</th><th>Boot</th>'
                   '<th>Ping</th><th>DNS</th><th>Gate</th></tr>')
        for c in runs[0]['cases']:
            d = c['device']
            g = lambda k: _e(d.get(k, '?'))
            out.append(f'<tr><td>{_e(c["label"])}</td><td class="mono">{g("avd")}</td><td class="mono">{g("api_level")} '
                       f'(Android {g("android_release")})</td><td class="mono">{g("system_image")}</td><td>{g("profile")}</td>'
                       f'<td class="mono">{g("screen")}</td><td class="mono">{g("avd_ram_mb")} MB / {g("avd_cores")}</td>'
                       f'<td class="mono">{g("device_locale")}</td>'
                       f'<td>{g("abi")}</td><td class="mono">{g("runner_os")} {g("runner_image")}</td>'
                       f'<td class="mono">{g("cpus")} vCPU / {g("ram_gb")} GB</td><td>{g("kvm")}</td>'
                       f'<td class="num">{g("boot_s")} s</td><td>{g("network")}</td><td>{g("dns")}</td>'
                       f'<td>{g("network_gate")}</td></tr>')
        out.append('</table></div>')
    out.append('<footer>Rebuilt from the public, neutral results of each run (case, class, attempts, time, ck step, '
               'device facts, short source SHA). No app data. Classes: PASS · PASS (retried) = passed after a retry · '
               'TEST FAIL = the private test failed at a ck step · INFRA = the runner lost the case (source fetch, '
               'dependency download, build, launch) · IGNORED (emulator) = lost to the emulator or CI host by a fixed '
               'rule (emulator offline, no DNS, no boot, job timeout without a result, system ANR, render ANR on a '
               '2-core emulator during a send); not a failure, not in the pass rate · MISSING = case file absent · CANCELLED = run '
               'stopped before the case reported.</footer>')
    return out


def _matrix_case(run):
    """Name of the case that spans several configurations in a run, or None."""
    names = [c['name'] for c in run['cases'] if c['device'].get('config')]
    multi = [n for n in dict.fromkeys(names) if names.count(n) > 1]
    return next((n for n in multi if n in MATRIX_CASES), multi[0] if multi else None)


def render_matrix(runs):
    """API x tier grid of the newest run that has matrix shards: class, locale, reply time per turn."""
    run = next((r for r in runs if _matrix_case(r)), None)
    if not run:
        return []
    name = _matrix_case(run)
    grid = {c['device']['config']: c for c in run['cases'] if c['name'] == name and c['device'].get('config')}
    out = [f'<h2>Configuration matrix · {_e(name)} · run #{run["id"]}</h2><div class="scroll"><table><tr><th>API</th>'
           + ''.join(f'<th>{_e(t)}</th>' for t in TIERS) + '</tr>']
    for api in sorted({int(k.split('-')[0][1:]) for k in grid if '-low-' not in k}):
        out.append(f'<tr><td class="mono">{api}</td>')
        for tier in TIERS:
            c = next((v for k, v in grid.items() if k.startswith(f'a{api}-{tier}-')), None)
            if not c:
                out.append('<td class="cell c-NONE">·</td>')
                continue
            times = ' '.join(f'{t["seconds"]}s' if t['status'] == 'ok' else t['status'] for t in c.get('turns', [])) or '–'
            step = f' {c["step"]}' if c['cls'] in STEP_CLASSES and c['step'] != '-' else ''
            out.append(f'<td><span class="pill c-{c["cls"]}">{_e(LABEL[c["cls"]] + step)}</span> '
                       f'<span class="mono">{_e(c["device"].get("locale", "?"))}</span><br>'
                       f'<span class="mono muted">{_e(times)}</span></td>')
        out.append('</tr>')
    out.append('</table></div>')
    low = next((v for k, v in grid.items() if '-low-' in k), None)
    if low:
        times = ' '.join(f'{t["seconds"]}s' if t['status'] == 'ok' else t['status'] for t in low.get('turns', [])) or '–'
        step = f' {low["step"]}' if low['cls'] in STEP_CLASSES and low['step'] != '-' else ''
        out.append(f'<p class="muted">Low-end · {config_label(low["device"])} · '
                   f'{_e(LABEL[low["cls"]] + step)} · {_e(times)}</p>')
    return out


TURN_CLASS = {'ok': 'PASS', 'no-reply': 'TEST', 'disconnected': 'TEST', 'empty': 'TEST', 'send-failed': 'TEST',
              'unreadable': 'MISSING'}


def render_turns(runs, repo):
    """Conversation section: per-turn reply time of each run's conversation case(s)."""
    rows = [(r, c) for r in runs for c in r['cases'] if c.get('turns')]
    if not rows:
        return []
    out = ['<h2>Conversation turns (reply time per turn)</h2>']
    r0, c0 = rows[0]
    scale = max([60] + [t['seconds'] for t in c0['turns']])
    out.append(f'<div class="kpi c-{c0["cls"]}" style="margin-bottom:10px"><span>latest · {_e(c0["name"])} · run '
               f'<span class="mono">#{r0["id"]}</span> · attempt {c0["attempts"]} · '
               f'{sum(t["status"] == "ok" for t in c0["turns"])}/5 turns</span>')
    for t in c0['turns']:
        cls = TURN_CLASS.get(t['status'], 'TEST')
        out.append(f'<div style="display:flex;align-items:center;gap:10px;margin-top:6px"><span class="mono" '
                   f'style="width:28px">T{t["n"]}</span><div class="bar" style="flex:1"><i class="c-{cls}" '
                   f'style="width:{max(2, 100 * t["seconds"] / scale):.0f}%;background:var(--c)"></i></div>'
                   f'<span class="mono" style="width:150px;text-align:right">{t["seconds"]} s'
                   f'{"" if t["status"] == "ok" else " · " + _e(t["status"])}</span></div>')
    out.append('</div>')
    medians = []
    for n in range(1, 6):
        vals = sorted(t['seconds'] for _, c in rows for t in c['turns'] if t['n'] == n and t['status'] == 'ok')
        medians.append(f'{vals[len(vals) // 2]} s' if vals else '–')
    out.append('<div class="scroll"><table><tr><th>Run</th><th>When (UTC)</th><th>Case</th><th>Scenario</th><th>Class</th>'
               '<th>Turns passed</th>' + ''.join(f'<th>T{n}</th>' for n in range(1, 6)) + '</tr>')
    out.append('<tr><td class="muted" colspan="6">median of passed turns</td>'
               + ''.join(f'<td class="num muted">{m}</td>' for m in medians) + '</tr>')
    locales = sorted({c['device'].get('locale') for _, c in rows} - {None})
    for loc in locales:
        vals_by_turn = []
        for n in range(1, 6):
            vals = sorted(t['seconds'] for _, c in rows if c['device'].get('locale') == loc
                          for t in c['turns'] if t['n'] == n and t['status'] == 'ok')
            vals_by_turn.append(f'{vals[len(vals) // 2]} s' if vals else '–')
        out.append(f'<tr><td class="muted" colspan="6">median of passed turns · {_e(loc)}</td>'
                   + ''.join(f'<td class="num muted">{m}</td>' for m in vals_by_turn) + '</tr>')
    for r, c in rows:
        cells = []
        for n in range(1, 6):
            t = next((x for x in c['turns'] if x['n'] == n), None)
            if not t:
                cells.append('<td class="num muted">–</td>')
            else:
                cls = TURN_CLASS.get(t['status'], 'TEST')
                txt = f'{t["seconds"]} s' if t['status'] == 'ok' else f'{t["status"]} {t["seconds"]} s'
                cells.append(f'<td class="num"><span class="pill c-{cls}">{_e(txt)}</span></td>')
        out.append(f'<tr><td class="mono"><a href="{_run_url(repo, r["id"])}">#{r["id"]} ↗</a></td>'
                   f'<td class="mono">{_e(r["created_at"].replace("T", " ")[:16])}</td><td>{_e(c["label"])}</td>'
                   f'<td class="mono">{_e(c["device"].get("scenario", "-"))}</td>'
                   f'<td><span class="pill c-{c["cls"]}">{_e(LABEL[c["cls"]])}</span></td>'
                   f'<td class="num">{sum(t["status"] == "ok" for t in c["turns"])}/5</td>' + ''.join(cells) + '</tr>')
    out.append('</table></div>')
    return out


# ------------------------------------------------------------------------------------------- cockpit

COCKPIT_CSS = """
.sws{display:flex;flex-direction:column;gap:6px}.cockpit.ioswall{height:auto;min-height:0;display:block}.ioswall .pnl>h3{align-items:center}.ioswall h3 .sw{margin-left:auto}
.ioshead{display:flex;align-items:center;gap:14px;margin:6px 0 10px}.iostiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}
.iostab{width:100%;border-collapse:collapse;margin-top:12px;font-size:12px}.iostab th,.iostab td{padding:5px 8px;border-top:1px solid var(--edge);text-align:left;white-space:nowrap}
.iostab th{color:var(--ink2);font-weight:600}.iostab a{color:inherit}
.cockpit{--bez:#0f141d;--bez2:#151c28;--edge:#232d3d;--ink:#e8eef8;--ink2:#9aa7ba;--glass:#0a0e15;
height:100vh;display:grid;grid-template-rows:auto minmax(0,1fr) auto;gap:10px;padding:10px 12px;
background:radial-gradient(ellipse at 50% -20%,#16202f 0,#07090d 60%);color:var(--ink)}
.pnl{background:linear-gradient(180deg,var(--bez2),var(--bez));border:1px solid var(--edge);border-radius:12px;
box-shadow:inset 0 1px 0 rgba(255,255,255,.05),0 6px 18px rgba(0,0,0,.45);padding:10px 12px;min-height:0;
display:flex;flex-direction:column}
.pnl>h3{margin:0 0 8px;font:600 10px/1 ui-sans-serif,system-ui,sans-serif;letter-spacing:.18em;text-transform:uppercase;
color:var(--ink2);display:flex;justify-content:space-between;gap:8px}.pnl>h3 em{font-style:normal;color:#6f7d92}
.dig{font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace;font-variant-numeric:tabular-nums;letter-spacing:.02em}
.lamp{display:inline-block;width:14px;height:14px;border-radius:50%;flex:none;
background:radial-gradient(circle at 35% 30%,#fff8 0,var(--c) 38%,color-mix(in srgb,var(--c) 55%,#000) 100%);
box-shadow:0 0 10px color-mix(in srgb,var(--c) 70%,transparent),inset 0 0 2px #0008}
.lamp.off{background:#232a36;box-shadow:inset 0 0 3px #000}
.top{display:grid;grid-template-columns:auto auto 1fr auto auto;align-items:center;gap:18px;padding:10px 16px}
.master{display:flex;align-items:center;gap:14px}.master .lamp{width:46px;height:46px}
.master b{display:block;font:700 22px/1.1 ui-monospace,Menlo,monospace;letter-spacing:.06em}
.master span{font-size:12px;color:var(--ink2)}
.readout{display:flex;gap:22px;flex-wrap:wrap}.readout div{display:flex;flex-direction:column;gap:2px}
.readout label{font-size:10px;letter-spacing:.16em;text-transform:uppercase;color:var(--ink2)}
.readout b{font:600 18px/1.1 ui-monospace,Menlo,monospace;font-variant-numeric:tabular-nums}
.tag{display:inline-block;padding:2px 8px;border:1px solid var(--edge);border-radius:6px;font:600 11px ui-monospace,Menlo,monospace;
background:var(--glass);color:var(--ink)}
.sw{display:inline-block;padding:7px 14px;border:1px solid #3a4a63;border-radius:8px;background:linear-gradient(#1b2433,#121925);
color:var(--ink);text-decoration:none;font:700 11px ui-monospace,Menlo,monospace;letter-spacing:.14em}
.sw:hover{border-color:#6f8ab3}
.mid{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:10px;min-height:0}
.right{display:grid;grid-template-rows:auto minmax(0,1fr);gap:10px;min-height:0}
.duo{display:grid;grid-template-columns:1fr 1fr;gap:10px;min-height:0}
.mx{flex:1;display:grid;grid-template-columns:54px repeat(3,minmax(0,1fr));grid-template-rows:auto repeat(5,minmax(0,1fr));gap:6px;min-height:0}
.lowend{margin-top:6px;display:flex;align-items:center;gap:8px;min-width:0}
.lowend .cell2{flex:1}
.mx .hd{font:600 10px ui-monospace,Menlo,monospace;letter-spacing:.14em;color:var(--ink2);text-transform:uppercase;
align-self:end;text-align:center;padding-bottom:2px}
.mx .api{grid-column:1;display:flex;flex-direction:column;justify-content:center;align-items:center;background:var(--glass);
border:1px solid var(--edge);border-radius:8px}.mx .api b{font:700 18px ui-monospace,Menlo,monospace}
.mx .api span{font-size:10px;color:var(--ink2)}
.cell2{background:var(--glass);border:1px solid var(--edge);border-left:3px solid var(--c);border-radius:8px;padding:6px 8px;
display:grid;grid-template-columns:auto 1fr auto;grid-template-rows:auto auto;column-gap:8px;row-gap:3px;align-items:center;
min-height:0;overflow:hidden}
.cell2 .cls{font:700 12px ui-monospace,Menlo,monospace;letter-spacing:.04em}
.cell2 .t{grid-column:1/4;font:500 11px ui-monospace,Menlo,monospace;color:var(--ink2);white-space:nowrap;overflow:hidden;
text-overflow:ellipsis}.cell2 .old{color:#6f7d92;font-size:10px}
.cell2.none{--c:#2a3242}.cell2.none .cls{color:#6f7d92}
.gauges{flex:1;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px;align-items:center;min-height:0}
.gauge{text-align:center;min-width:0}.gauge svg{width:100%;max-height:150px;display:block}
.gauge .fx{font:600 10px ui-monospace,Menlo,monospace;color:#6f7d92}.gauge .fx b{color:var(--test)}
.gauge .lb{font:600 10px ui-monospace,Menlo,monospace;color:var(--ink2);letter-spacing:.12em}
.note{font-size:12px;color:var(--ink2);margin-top:6px}.note b{color:var(--ink)}
.locs{display:flex;flex-wrap:wrap;gap:6px 18px;margin-top:8px;font-size:12px;color:var(--ink2)}
.hist{margin-top:auto;border-top:1px solid var(--edge);padding-top:6px;font:11px/1.7 ui-monospace,Menlo,monospace;color:var(--ink2)}
.hist a{color:inherit;text-decoration:none;display:flex;gap:8px;align-items:center}.hist .lamp{width:9px;height:9px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 12px;font-size:12px;align-content:start}
.kv dt{color:var(--ink2);text-transform:uppercase;font-size:10px;letter-spacing:.14em;align-self:center}
.kv dd{margin:0;font-family:ui-monospace,Menlo,monospace}
.big{font:700 28px/1 ui-monospace,Menlo,monospace;letter-spacing:.04em}
.oth{display:grid;gap:8px 10px;align-items:center;font-size:12px}.oth .hd{font:600 9px ui-monospace,Menlo,monospace;color:var(--ink2);letter-spacing:.06em}
.oth .nm{font-size:13px}.oth .oc{display:flex;align-items:center;gap:6px;min-width:0;white-space:nowrap;overflow:hidden}.oth .oc .dig{font-size:11px;line-height:1.25;color:var(--ink2)}.oth .oc .dig small{font-size:10px;color:var(--ink3,var(--ink2))}
.trend{padding:8px 12px}.trend svg{width:100%;height:46px;display:block}
.chain{display:flex;justify-content:space-around;margin:4px 0 6px}.chain a{display:flex;padding:3px}.chain .lamp{width:16px;height:16px}
.legend2{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:11px;color:var(--ink2)}.legend2 span{display:flex;align-items:center;gap:5px}
.legend2 .lamp{width:10px;height:10px}
.overlay{display:none;position:fixed;inset:0;background:#07090df2;overflow:auto;z-index:5}
.overlay:target{display:block}.overlay main{position:relative}.overlay .close{position:sticky;top:10px;float:right;z-index:6}
@media (max-width:900px){.cockpit{height:auto;padding:8px}.top{grid-template-columns:minmax(0,1fr);gap:10px}
.mid,.duo{grid-template-columns:minmax(0,1fr)}.right{grid-template-rows:auto}.pnl>h3 em{display:none}
.mx{grid-template-columns:38px repeat(3,minmax(0,1fr));grid-template-rows:auto repeat(5,minmax(64px,auto));gap:4px}
.cell2{grid-template-columns:auto minmax(0,1fr);padding:5px 6px}.cell2 .tag{grid-column:1/3;justify-self:start;font-size:10px}
.cell2 .cls{font-size:10px}.cell2 .t{font-size:10px;white-space:normal}.mx .api b{font-size:15px}
.gauges{grid-template-columns:repeat(3,minmax(0,1fr))}.legend2{flex-wrap:wrap}.oth .oc .dig{display:none}}
@media (max-height:780px) and (min-width:901px){.cockpit{height:auto;min-height:100vh}.mx{grid-template-rows:auto repeat(5,78px)}}
"""

TRIGGER_LABEL = {'schedule': 'NIGHTLY', 'repository_dispatch': 'STAGING', 'workflow_dispatch': 'MANUAL', 'push': 'PUSH'}
# Master caution lamp: green all passed, amber passed after retries or lost by the runner, red a test failure.
MASTER = {'PASS': 'PASS', 'FLAKY': 'FLAKY', 'INFRA': 'FLAKY', 'CANCELLED': 'FLAKY', 'TEST': 'TEST', 'MISSING': 'TEST',
          'EMULATOR': 'EMULATOR'}
TURN_LIMIT_S = 120  # the conversation test's reply timeout per turn


def _pct(vals, q):
    """Nearest-rank percentile of a non-empty list."""
    vals = sorted(vals)
    return vals[max(0, min(len(vals) - 1, -(-len(vals) * q // 100) - 1))]


def _lamp(cls, extra=''):
    return f'<i class="lamp c-{_e(cls)} {extra}"></i>'


def _gauge(n, p50, p95, samples, failed=0):
    """Semicircle 0..TURN_LIMIT_S: arc filled to p50, tick at p95, digits in the hub."""

    def pt(v, r):
        a = math.pi * (1 - min(max(v, 0), TURN_LIMIT_S) / TURN_LIMIT_S)
        return 60 + r * math.cos(a), 62 - r * math.sin(a)
    x0, y0 = pt(0, 46)
    x1, y1 = pt(TURN_LIMIT_S, 46)
    track = f'M{x0:.1f},{y0:.1f} A46,46 0 0 1 {x1:.1f},{y1:.1f}'
    body = [f'<path d="{track}" fill="none" stroke="#232d3d" stroke-width="9" stroke-linecap="round"/>']
    for v in range(0, TURN_LIMIT_S + 1, 30):
        a, b = pt(v, 37), pt(v, 41)
        body.append(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" stroke="#4a5870" stroke-width="1.5"/>')
    if p50 is not None:
        xe, ye = pt(p50, 46)
        body.append(f'<path d="M{x0:.1f},{y0:.1f} A46,46 0 0 1 {xe:.1f},{ye:.1f}" fill="none" stroke="#4fc3f7" '
                    f'stroke-width="9" stroke-linecap="round"/>')
        a, b = pt(p95, 36), pt(p95, 56)
        body.append(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" stroke="#fbb315" '
                    f'stroke-width="3" stroke-linecap="round"/>')
        hub = (f'<text x="60" y="56" text-anchor="middle" class="dig" fill="#e8eef8" font-size="20" font-weight="700">'
               f'{p50}s</text><text x="60" y="72" text-anchor="middle" class="dig" fill="#9aa7ba" font-size="10">'
               f'p95 {p95}s · n{samples}</text>')
    else:
        hub = '<text x="60" y="58" text-anchor="middle" class="dig" fill="#6f7d92" font-size="16">–</text>'
    tip = f'Turn {n}: p50 {p50} s, p95 {p95} s over {samples} replied turns' if p50 is not None else f'Turn {n}: no data'
    return (f'<div class="gauge" title="{_e(tip)}"><svg viewBox="0 0 120 78" role="img" aria-label="{_e(tip)}">'
            + ''.join(body) + hub + f'</svg><div class="lb">T{n}</div>'
            f'<div class="fx">{"<b>" + str(failed) + "× failed</b>" if failed else "no failure"}</div></div>')


def _matrix_cells(runs):
    """Latest known result per configuration of the matrix case, newest run first."""
    cells, newest = {}, None
    for r in runs:
        for c in r['cases']:
            cfg = c['device'].get('config')
            if cfg and c['name'] in MATRIX_CASES and cfg not in cells:
                cells[cfg] = (r, c)
                newest = newest or r['id']
    return cells, newest


def _incident_history(runs, repo, latest):
    rows = [(r, c) for r in runs for c in r['cases'] if c['cls'] in ('TEST', 'INFRA', 'MISSING') and c is not latest][:4]
    if not rows:
        return ''
    return '<div class="hist">' + ''.join(
        f'<a href="{_run_url(repo, r["id"])}" title="{_e(c["label"])}">{_lamp(c["cls"])}<span>{_e(r["created_at"][5:10])}</span>'
        f'<span>{_e(c["step"])}</span><span>{_e(config_label(c["device"]) if c["device"].get("config") else c["name"])}</span></a>'
        for r, c in rows) + '</div>'


def render_cockpit(runs, repo, nightly, generated):
    out = ['<div class="cockpit">']
    last = runs[0] if runs else None
    # --- top strip: master lamp, when, trigger, pass rate, source
    if last:
        rc = run_class(last)
        passed, judged, ignored = run_rate(last)
        rate = _rate_txt(passed, judged)
        out.append('<section class="pnl top">'
                   f'<div class="master" title="{_e(LABEL.get(rc, rc))}">{_lamp(MASTER.get(rc, "TEST"))}'
                   f'<div><b>{_e(LABEL.get(rc, "NO DATA"))}</b><span>latest run · {passed}/{judged} judged · {ignored} ignored</span></div></div>'
                   '<div class="readout">'
                   f'<div><label>When (UTC)</label><b>{_e(last["created_at"].replace("T", " ")[:16])}</b></div>'
                   f'<div><label>Trigger</label><b>{_e(TRIGGER_LABEL.get(last["event"], "OTHER"))}</b></div>'
                   f'<div><label>Pass rate</label><b>{_e(rate)}</b></div>'
                   f'<div><label>Ignored</label><b style="color:var(--emu)">{ignored}</b></div>'
                   f'<div><label>Wall time</label><b>{_dur(last["total_s"])}</b></div></div>'
                   '<div class="readout">'
                   f'<div><label>Source</label><b>{_e(last["source"])}</b></div>'
                   f'<div><label>Seed</label><b>{_e(last.get("seed") or "–")}</b></div>'
                   f'<div><label>Nightly</label><b>{_e(nightly.upper())}</b></div></div>'
                   f'<a class="sw" href="{_run_url(repo, last["id"])}">RUN #{last["id"]} ↗</a>'
                   '<span class="sws"><a class="sw" href="#ios">iOS ▾</a><a class="sw" href="#data">DATA ▸</a></span></section>')
    else:
        out.append('<section class="pnl top"><div class="master">' + _lamp('NONE', 'off')
                   + '<div><b>NO DATA</b><span>no completed run yet</span></div></div><span></span><span></span><span></span>'
                   '<a class="sw" href="#data">DATA ▸</a></section>')
    out.append('<div class="mid">')
    # --- configuration matrix
    cells, newest = _matrix_cells(runs)
    out.append('<section class="pnl"><h3>Configuration matrix · chat-conversation <em>API × device tier · lamp · locale · '
               'reply s per turn</em></h3><div class="mx"><span></span>'
               + ''.join(f'<span class="hd">{t}</span>' for t in TIERS))
    by_id = {c['id']: c for c in configs()}
    for api in reversed(APIS):
        out.append(f'<div class="api"><b>{ANDROID[api]}</b><span>API {api}</span></div>')
        for tier in TIERS:
            cfg = next(c for c in by_id.values() if c['api'] == api and c['tier'] == tier)
            loc = cfg['locale']
            if cfg['id'] not in cells:
                out.append(f'<div class="cell2 none" title="{_e(cfg["id"])}: not run yet">{_lamp("NONE", "off")}'
                           f'<span class="cls">NO DATA</span><span class="tag">{_e(loc)}</span><span class="t">–</span></div>')
                continue
            r, c = cells[cfg['id']]
            turns = c.get('turns') or []
            times = ' · '.join(f'{t["seconds"]}' if t['status'] == 'ok' else t['status'].upper() for t in turns) or '–'
            step = f' {c["step"]}' if c['cls'] in STEP_CLASSES and c['step'] != '-' else ''
            old = '' if r['id'] == newest else f'<span class="old"> · run #{r["id"]}</span>'
            tip = (f'{c["label"]} · {LABEL[c["cls"]]}{step} · {c["attempts"]} attempt(s) · run #{r["id"]} '
                   f'{r["created_at"][:16]} · scenario {c["device"].get("scenario", "-")} · device locale '
                   f'{c["device"].get("device_locale", "?")}')
            out.append(f'<a class="cell2 c-{c["cls"]}" href="{_run_url(repo, r["id"])}" title="{_e(tip)}" '
                       f'style="text-decoration:none;color:inherit">{_lamp(c["cls"])}'
                       f'<span class="cls">{_e(LABEL[c["cls"]] + step)}</span><span class="tag">{_e(loc)}</span>'
                       f'<span class="t">{_e(times)}{old}</span></a>')
    out.append('</div>')
    low_cfg = next(c for c in configs() if c['tier'] == 'low')
    if low_cfg['id'] not in cells:
        out.append(f'<div class="lowend"><span class="hd">low</span><div class="cell2 none" title="{_e(low_cfg["id"])}: not run yet">'
                   f'{_lamp("NONE", "off")}<span class="cls">NO DATA</span><span class="tag">API 29 · 2 GB · {_e(low_cfg["locale"])}</span>'
                   f'<span class="t">–</span></div></div>')
    else:
        r, c = cells[low_cfg['id']]
        turns = c.get('turns') or []
        times = ' · '.join(f'{t["seconds"]}' if t['status'] == 'ok' else t['status'].upper() for t in turns) or '–'
        step = f' {c["step"]}' if c['cls'] in STEP_CLASSES and c['step'] != '-' else ''
        old = '' if r['id'] == newest else f'<span class="old"> · run #{r["id"]}</span>'
        tip = (f'{c["label"]} · {LABEL[c["cls"]]}{step} · {c["attempts"]} attempt(s) · run #{r["id"]} '
               f'{r["created_at"][:16]} · scenario {c["device"].get("scenario", "-")} · device locale '
               f'{c["device"].get("device_locale", "?")}')
        out.append(f'<div class="lowend"><span class="hd">low</span>'
                   f'<a class="cell2 c-{c["cls"]}" href="{_run_url(repo, r["id"])}" title="{_e(tip)}" '
                   f'style="text-decoration:none;color:inherit">{_lamp(c["cls"])}'
                   f'<span class="cls">{_e(LABEL[c["cls"]] + step)}</span>'
                   f'<span class="tag">API 29 · 2 GB · {_e(low_cfg["locale"])}</span>'
                   f'<span class="t">{_e(times)}{old}</span></a></div>')
    out.append('</section>')
    # --- right column: chat latency, then incident + single-config cases
    out.append('<div class="right">')
    conv = [c for r in runs for c in r['cases'] if c.get('turns')]
    gauges, fails = [], {}
    for n in range(1, 6):
        vals = [t['seconds'] for c in conv for t in c['turns'] if t['n'] == n and t['status'] == 'ok']
        for c in conv:
            for t in c['turns']:
                if t['n'] == n and t['status'] != 'ok':
                    fails.setdefault(n, []).append(t['status'])
        gauges.append(_gauge(n, _pct(vals, 50) if vals else None, _pct(vals, 95) if vals else None, len(vals),
                             len(fails.get(n, []))))
    worst = max(fails, key=lambda k: len(fails[k])) if fails else None
    worst_txt = (f'Most failed turn: <b>T{worst}</b> ({len(fails[worst])}× · '
                 f'{_e(max(set(fails[worst]), key=fails[worst].count))})' if worst else 'No failed turn in the window')
    loc_cells = []
    for loc in ('en-GB', 'ja-JP', 'en-US'):
        vals = [t['seconds'] for c in conv if c['device'].get('locale') == loc for t in c['turns'] if t['status'] == 'ok']
        conv_loc = [c for c in conv if c['device'].get('locale') == loc]
        full = sum(all(t['status'] == 'ok' for t in c['turns']) and len(c['turns']) == 5 for c in conv_loc)
        loc_cells.append(f'<span><span class="tag">{loc}</span> <span class="dig">p50 {_pct(vals, 50) if vals else "–"}s · '
                         f'p95 {_pct(vals, 95) if vals else "–"}s · {full}/{len(conv_loc)} full</span></span>')
    out.append(f'<section class="pnl"><h3>Chat reply time per turn <em>p50 arc · p95 tick · 0–{TURN_LIMIT_S} s · '
               f'{len(conv)} conversations</em></h3><div class="gauges">' + ''.join(gauges)
               + f'</div><div class="note">{worst_txt}</div><div class="locs">' + ''.join(loc_cells) + '</div></section>')
    out.append('<div class="duo">')
    incident = next(((r, c) for r in runs for c in r['cases'] if c['cls'] in ('TEST', 'INFRA', 'MISSING')), None)
    if incident:
        r, c = incident
        n_inc = sum(c2['cls'] in ('TEST', 'INFRA', 'MISSING') for r2 in runs for c2 in r2['cases'])
        out.append(f'<section class="pnl c-{c["cls"]}"><h3>Last incident <em>{n_inc} in window</em></h3>'
                   f'<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">{_lamp(c["cls"])}'
                   f'<span class="big">{_e(c["step"] if c["step"] != "-" else LABEL[c["cls"]])}</span></div><dl class="kv">'
                   f'<dt>Class</dt><dd>{_e(LABEL[c["cls"]])}</dd><dt>Case</dt><dd>{_e(c["name"])}</dd>'
                   f'<dt>Config</dt><dd>{_e(config_label(c["device"]))}</dd>'
                   f'<dt>Run</dt><dd><a href="{_run_url(repo, r["id"])}">#{r["id"]} ↗</a> · '
                   f'{_e(r["created_at"].replace("T", " ")[:16])}</dd></dl>'
                   + _incident_history(runs, repo, c) + '</section>')
    else:
        out.append('<section class="pnl"><h3>Last incident</h3><div style="display:flex;align-items:center;gap:10px">'
                   f'{_lamp("PASS")}<span class="big">CLEAR</span></div></section>')
    single = next((r for r in runs if any(c['name'] not in MATRIX_CASES for c in r['cases'])), None)
    others = [c for c in (single['cases'] if single else []) if c['name'] not in MATRIX_CASES]
    cfgs = list(dict.fromkeys(c['device'].get('config', '-') for c in others))
    out.append('<section class="pnl"><h3>Other cases <em>' + (f'run #{single["id"]}' if single else 'no data')
               + '</em></h3><div class="oth" style="grid-template-columns:auto repeat(' + str(max(1, len(cfgs))) + ',minmax(0,1fr))">'
               + '<span></span>' + ''.join(
                   f'<span class="hd">{_e(config_label({"config": k, "tier": k.split("-")[1], "locale": k[-5:-3] + "-" + k[-2:].upper()}) if k != "-" else "-")}</span>'
                   for k in cfgs))
    for name in dict.fromkeys(c['name'] for c in others):
        out.append(f'<span class="nm">{_e(name)}</span>')
        for k in cfgs:
            c = next((x for x in others if x['name'] == name and x['device'].get('config', '-') == k), None)
            if not c:
                out.append('<span>·</span>')
                continue
            step = f' {c["step"]}' if c['cls'] in STEP_CLASSES and c['step'] != '-' else ''
            out.append(f'<span class="oc" title="{_e(c["label"] + " · " + LABEL[c["cls"]] + step + " · " + str(c["attempts"]) + " attempt(s) · " + _dur(c["seconds"]))}">'
                       f'{_lamp(c["cls"])}<span class="dig">{_e(SHORT[c["cls"]])}'
                       + (f'<br><small>{_e(step.strip())}</small>' if step else '') + '</span></span>')
    out.append('</div></section></div></div></div>')
    # --- trend strip: one lamp per run (oldest left), pass-rate sparkline, retried and INFRA counts
    seq = list(reversed(runs[:30]))
    w, h = 1000, 46
    step_x = w / max(1, len(seq))
    svg = [f'<svg viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" aria-label="Pass rate of the last {len(seq)} runs">',
           f'<line x1="0" y1="2" x2="{w}" y2="2" stroke="#1a2230"/><line x1="0" y1="{h - 2}" x2="{w}" y2="{h - 2}" stroke="#232d3d"/>']
    pts, chain = [], []
    for i, r in enumerate(seq):
        cx = step_x * (i + 0.5)
        judged = [c for c in r['cases'] if c['cls'] in ('PASS', 'FLAKY', 'TEST')]
        if judged:
            rate = sum(c['cls'] != 'TEST' for c in judged) / len(judged)
            pts.append(f'{cx:.1f},{h - 4 - (h - 8) * rate:.1f}')
        flaky = sum(c['cls'] == 'FLAKY' for c in r['cases'])
        infra = sum(c['cls'] == 'INFRA' for c in r['cases'])
        emu = sum(c['cls'] == 'EMULATOR' for c in r['cases'])
        for k, (num, col) in enumerate(((flaky, 'var(--flaky)'), (infra, 'var(--infra)'), (emu, 'var(--emu)'))):
            if num:
                bh = min(h - 6, 5 * num)
                svg.append(f'<rect x="{cx - 14 + 10 * k:.1f}" y="{h - 2 - bh}" width="8" height="{bh}" fill="{col}" opacity=".8"/>')
        rcls = run_class(r)
        tip = (f'#{r["id"]} · {r["created_at"][:16]} · {TRIGGER_LABEL.get(r["event"], "OTHER")} · {LABEL.get(rcls, rcls)} · '
               f'{flaky} retried · {infra} INFRA · {emu} ignored')
        chain.append(f'<a href="{_run_url(repo, r["id"])}" title="{_e(tip)}">{_lamp(rcls)}</a>')
    if len(pts) > 1:
        svg.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="#4fc3f7" stroke-width="2" '
                   'vector-effect="non-scaling-stroke"/>')
    svg.append('</svg>')
    svg.append('<div class="chain">' + ''.join(chain) + '</div>')
    tot_flaky = sum(c['cls'] == 'FLAKY' for r in seq for c in r['cases'])
    tot_infra = sum(c['cls'] == 'INFRA' for r in seq for c in r['cases'])
    tot_emu = sum(c['cls'] == 'EMULATOR' for r in seq for c in r['cases'])
    out.append(f'<section class="pnl trend"><h3>Trend · last {len(seq)} runs (oldest left) <em>line = pass rate excl. INFRA '
               f'and ignored · bars = retried / INFRA / ignored per run · {tot_flaky} retried · {tot_infra} INFRA · '
               f'{tot_emu} ignored</em></h3>' + ''.join(svg)
               + '<div class="legend2">' + ''.join(f'<span>{_lamp(k)}{_e(LABEL[k])}</span>'
                                                   for k in ('PASS', 'FLAKY', 'TEST', 'INFRA', 'EMULATOR', 'MISSING', 'CANCELLED'))
               + f'<span style="margin-left:auto">generated {_e(generated)} UTC · neutral public results only</span></div></section>')
    out.append('</div>')
    return out


IOS_CASES = ('onboarding', 'chat')


def render_ios(runs, repo):
    """iOS Simulator panel: latest result per case, build and boot times, then one row per recent run."""
    out = ['<div class="cockpit ioswall" id="ios"><section class="pnl"><h3>iOS Simulator · free macOS runner '
           f'<em>last {len(runs)} runs with a public report · 3D and voice audio off on the simulator</em>'
           f'<a class="sw" href="https://github.com/{_e(repo)}/actions/workflows/{IOS_WORKFLOW}">iOS runs ↗</a></h3>']
    if not runs:
        out.append('<p class="dim">No iOS run with a public report yet.</p></section></div>')
        return out
    names = [n for n in IOS_CASES if any(c['name'] == n for r in runs for c in r['cases'])]
    names += sorted({c['name'] for r in runs for c in r['cases']} - set(names))
    last = runs[0]
    io = last.get('ios', {})
    tiles = []
    for n in names:
        c = next((c for c in last['cases'] if c['name'] == n), None)
        if not c:
            continue
        step = f' {c["step"]}' if c['cls'] in STEP_CLASSES and c['step'] != '-' else ''
        hist = [next((x for x in r['cases'] if x['name'] == n), None) for r in runs]
        judged = [x for x in hist if x and x['cls'] in JUDGED]
        passed = sum(x['cls'] in ('PASS', 'FLAKY') for x in judged)
        tiles.append(f'<div class="cell2 c-{c["cls"]}">{_lamp(c["cls"])}<span class="cls">{_e(n)} · '
                     f'{_e(LABEL[c["cls"]] + step)}</span><span class="tag">{_e(c["mode"])}</span>'
                     f'<span class="t">{_dur(c["seconds"])} · {passed}/{len(judged)} passed in window</span></div>')
    facts = ' · '.join(x for x in (
        f'{io["simulator"]} iOS {io["ios"]}' if io.get('simulator') and io.get('ios') else '',
        f'Xcode {io["xcode"]}' if io.get('xcode') else '',
        f'build {_dur(int(io["build_s"]))}' if io.get('build_s') else '',
        f'boot {io["boot_s"]} s' if io.get('boot_s') else '',
        (f'ccache {io["ccache_direct_cache_hit"]} hit / {io.get("ccache_cache_miss", "0")} miss'
         if io.get('ccache_direct_cache_hit') else ''),
        f'wall {_dur(last["total_s"])}') if x)
    out.append(f'<div class="ioshead"><a class="sw" href="{_run_url(repo, last["id"])}">RUN #{last["id"]} ↗</a>'
               f'<span class="dig">{_e(last["created_at"].replace("T", " ")[:16])} UTC · source {_e(last["source"])} · '
               f'{_e(facts)}</span></div><div class="iostiles">' + ''.join(tiles) + '</div>')
    head = ''.join(f'<th>{_e(n)}</th>' for n in names)
    rows = []
    for r in runs:
        io = r.get('ios', {})
        cells = []
        for n in names:
            c = next((c for c in r['cases'] if c['name'] == n), None)
            cells.append('<td>–</td>' if not c else
                         f'<td>{_lamp(c["cls"])} {_e(LABEL[c["cls"]])}'
                         f'{" " + _e(c["step"]) if c["cls"] in STEP_CLASSES and c["step"] != "-" else ""}</td>')
        rows.append(f'<tr><td><a href="{_run_url(repo, r["id"])}">{_e(r["created_at"].replace("T", " ")[:16])}</a></td>'
                    f'<td>{_e(TRIGGER_LABEL.get(r["event"], "OTHER"))}</td><td class="mono">{_e(r["source"])}</td>'
                    + ''.join(cells)
                    + f'<td>{_dur(int(io["build_s"])) if io.get("build_s") else "–"}</td>'
                    f'<td>{_e(io.get("ios", "–"))}</td><td>{_dur(r["total_s"])}</td></tr>')
    out.append('<table class="iostab"><thead><tr><th>When (UTC)</th><th>Trigger</th><th>Source</th>' + head
               + '<th>Build</th><th>iOS</th><th>Wall</th></tr></thead><tbody>' + ''.join(rows)
               + '</tbody></table></section></div>')
    return out


def render(runs, repo, nightly, generated):
    """One-screen Android cockpit, the iOS panel below it; the full Android tables sit in the DATA overlay (#data)."""
    android = [r for r in runs if r.get('platform', 'android') == 'android']
    ios = [r for r in runs if r.get('platform') == 'ios']
    return '\n'.join(['<!doctype html><html lang="en"><head><meta charset="utf-8">',
                      '<meta name="viewport" content="width=device-width,initial-scale=1">',
                      '<title>Detox Pit Wall</title>', f'<style>{CSS}{COCKPIT_CSS}</style></head><body>']
                     + render_cockpit(android, repo, nightly, generated)
                     + render_ios(ios, repo)
                     + ['<div id="data" class="overlay"><main><a class="sw close" href="#">CLOSE ✕</a>']
                     + render_detail(android, repo, nightly, generated)
                     + ['</main></div></body></html>'])


# --------------------------------------------------------------------------------------------- fetch

def _gh(args):
    return subprocess.run(['gh'] + args, check=True, capture_output=True, text=True).stdout


def fetch(repo, out, limit):
    if not _ok(repo, REPO_RE):
        raise SystemExit('invalid repo')
    total = 0
    for platform, workflow, artifacts in SOURCES:
        try:
            listing = json.loads(_gh(['api', f'repos/{repo}/actions/workflows/{workflow}/runs?per_page=100&status=completed']))
        except subprocess.CalledProcessError:
            print(f'{platform}: no runs listed')
            continue
        picked = 0
        for r in listing.get('workflow_runs', []):
            if picked >= limit:
                break
            if r.get('conclusion') == 'skipped' or r.get('event') == 'push' and r.get('conclusion') != 'success' and platform == 'android':
                continue
            run_id = _int(r.get('id'), 10 ** 15)
            if not run_id:
                continue
            folder = os.path.join(out, str(run_id))
            os.makedirs(folder, exist_ok=True)
            got = False
            for name in artifacts:
                if subprocess.run(['gh', 'run', 'download', str(run_id), '-R', repo, '-n', name, '-D', folder],
                                  capture_output=True).returncode == 0:
                    got = True
                    break
            if not got and (platform == 'ios' or r.get('conclusion') == 'cancelled'):
                continue  # nothing to show: cancelled before any result, or an iOS run before the public report
            try:
                start = datetime.strptime(r.get('run_started_at') or r['created_at'], '%Y-%m-%dT%H:%M:%SZ')
                end = datetime.strptime(r['updated_at'], '%Y-%m-%dT%H:%M:%SZ')
                duration = int((end - start).total_seconds())
            except (KeyError, ValueError):
                duration = 0
            meta = {k: r.get(k) for k in ('id', 'created_at', 'event', 'conclusion', 'head_branch')}
            # The VPS timer's nightly dispatch counts as the nightly it replaces.
            if meta.get('event') == 'repository_dispatch' and r.get('display_title') == NIGHTLY_TITLE:
                meta['event'] = 'schedule'
            meta['duration_s'] = duration
            meta['platform'] = platform
            with open(os.path.join(folder, 'meta.json'), 'w', encoding='utf-8') as f:
                json.dump(meta, f)
            picked += 1
        print(f'{platform}: fetched {picked} runs')
        total += picked
    print(f'fetched {total} runs')


def main(argv=None):
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('fetch')
    f.add_argument('--repo', required=True)
    f.add_argument('--out', required=True)
    f.add_argument('--limit', type=int, default=30)
    b = sub.add_parser('build')
    b.add_argument('--runs', required=True)
    b.add_argument('--out', required=True)
    b.add_argument('--repo', required=True)
    b.add_argument('--nightly', default='on')
    a = p.parse_args(argv)
    if a.cmd == 'fetch':
        fetch(a.repo, a.out, max(1, min(a.limit, 60)))
        return 0
    if not _ok(a.repo, REPO_RE):
        raise SystemExit('invalid repo')
    runs = load_runs(a.runs)
    os.makedirs(a.out, exist_ok=True)
    generated = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')
    nightly = 'off' if a.nightly == 'off' else 'on'
    with open(os.path.join(a.out, 'index.html'), 'w', encoding='utf-8') as fh:
        fh.write(render(runs, a.repo, nightly, generated))
    names, per_case, totals = stats([r for r in runs if r['platform'] == 'android'])
    with open(os.path.join(a.out, 'data.json'), 'w', encoding='utf-8') as fh:
        json.dump({'generated': generated, 'nightly': nightly, 'per_case': per_case, 'totals': totals,
                   'runs': runs}, fh, indent=1)
    print(f'built dashboard from {len(runs)} runs')
    return 0


if __name__ == '__main__':
    sys.exit(main())
