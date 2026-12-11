"""Pit-wall dashboard for the private Android Detox runs, rebuilt from scratch on every run.

Stateless: it lists the last N completed `Private Android Detox` runs, reads back each run's
neutral public result (`detox-android-report` JSON, or the older `detox-android-junit` XML) and
renders one static page. Only values that pass the same whitelist as the public report are kept
(case names, shard ids, PASS/FAIL/INFRA, attempts, seconds, ck-NN or infra-<stage> steps, guest/account,
emulator and configuration facts (API, tier, locale, neutral scenario id and seed), 8-character source SHA, run id/time/trigger). No selectors, URLs other than the
run links on github.com, tokens, screenshots or app logs ever reach the page.

  python3 dashboard.py fetch --repo owner/name --out runs [--limit 30]   (needs gh + GH_TOKEN)
  python3 dashboard.py build --runs runs --out site --repo owner/name [--nightly on|off]
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from detox_report import CASE_RE, DEVICE_KEYS, MODES, SHARD_RE, STEP_RE, TIERS, TURN_STATUSES, classify, config_label, shard_case

WORKFLOW = 'detox-android.yml'
REPO_RE = r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}'
TRIGGERS = r'schedule|repository_dispatch|workflow_dispatch|push'
CONCLUSIONS = r'success|failure|cancelled|timed_out|startup_failure|neutral|action_required|stale'
CLASSES = ('PASS', 'FLAKY', 'TEST', 'INFRA', 'MISSING', 'CANCELLED')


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
    status = c.get('status') if c.get('status') in ('PASS', 'FAIL', 'INFRA', 'MISSING', 'NO-RESULT') else 'FAIL'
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
            'total_s': _int(data.get('total_s')), 'cases': cases}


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
            'duration_s': _int(m.get('duration_s'))}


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
        for fname, parser in (('detox-android-report.json', parse_report_json), ('detox-android-junit.xml', parse_junit)):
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
        judged = counts['PASS'] + counts['FLAKY'] + counts['TEST']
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
--test:#ff5468;--infra:#5aa9ff;--missing:#a77bff;--none:#2a3242}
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
.c-MISSING{--c:var(--missing)}.c-NONE,.c-CANCELLED{--c:var(--none)}.c-CANCELLED a,.c-CANCELLED.pill{color:var(--dim)}.btn{display:inline-block;padding:6px 12px;border:1px solid var(--line);
border-radius:8px;text-decoration:none;background:#182033}.btn:hover{border-color:var(--dim)}
footer{margin-top:28px;color:var(--dim);font-size:12px}
"""

LABEL = {'PASS': 'PASS', 'FLAKY': 'PASS (retried)', 'TEST': 'TEST FAIL', 'INFRA': 'INFRA', 'MISSING': 'MISSING',
         'CANCELLED': 'CANCELLED', 'NONE': 'NO DATA'}


def _e(v):
    return html.escape(str(v), quote=True)


def _run_url(repo, run_id):
    return f'https://github.com/{repo}/actions/runs/{run_id}'


def _dur(s):
    return f'{s // 60}m{s % 60:02d}s' if s else '–'


def run_class(run):
    classes = [c['cls'] for c in run['cases']]
    if not classes:
        return 'CANCELLED' if run['conclusion'] == 'cancelled' else 'INFRA'
    for k in ('TEST', 'MISSING', 'INFRA', 'CANCELLED', 'FLAKY'):
        if k in classes:
            return k
    return 'PASS'


def render(runs, repo, nightly, generated):
    names, per_case, totals = stats(runs)
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width,initial-scale=1">',
           '<title>Detox Pit Wall</title>', f'<style>{CSS}</style></head><body><main>',
           '<header><h1>Android Detox · Pit wall</h1>',
           f'<span class="muted">last {len(runs)} runs · generated {_e(generated)} UTC · nightly '
           f'<b>{_e(nightly)}</b></span>',
           f'<a class="btn" href="https://github.com/{_e(repo)}/actions/workflows/{WORKFLOW}">All runs ↗</a></header>']
    if runs:
        last = runs[0]
        rc = run_class(last)
        passed = sum(c['cls'] in ('PASS', 'FLAKY') for c in last['cases'])
        out.append(f'<div class="hero c-{rc}"><span class="big">{_e(LABEL.get(rc, "NO DATA"))}</span>'
                   f'<span class="mono">{passed}/{len(last["cases"])} cases</span>'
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
                       f'<dt>step</dt><dd>{_e(c["step"])}</dd><dt>mode</dt><dd>{_e(c["mode"])}</dd>'
                       f'<dt>emulator</dt><dd>API {_e(d.get("api_level", "?"))} · {_e(d.get("abi", "?"))} · '
                       f'{_e(d.get("profile", "?"))}</dd>'
                       + (f'<dt>locale</dt><dd>{_e(d.get("device_locale", "?"))} · {_e(d.get("scenario", "-"))}</dd>'
                          if d.get('config') else '')
                       + f'<dt>boot / net</dt><dd>{_e(d.get("boot_s", "?"))} s · '
                       f'ping {_e(d.get("network", "?"))} · dns {_e(d.get("dns", "?"))}</dd>'
                       + (f'<dt>turns</dt><dd>{sum(t["status"] == "ok" for t in c["turns"])}/5 · '
                          + ' '.join(f'{t["seconds"]}s' if t['status'] == 'ok' else t['status'] for t in c['turns'])
                          + '</dd>' if c.get('turns') else '') + '</dl></div>')
        out.append('</div>')
    judged = totals['PASS'] + totals['FLAKY'] + totals['TEST']
    out.append('<h2>Window totals</h2><div class="strip">')
    for label, val, cls in (('cases passed', f'{round(100 * (totals["PASS"] + totals["FLAKY"]) / judged)}%' if judged else '–', 'PASS'),
                            ('test failures', totals['TEST'], 'TEST'), ('infra losses', totals['INFRA'], 'INFRA'),
                            ('passed after retry', totals['FLAKY'], 'FLAKY'),
                            ('runs green', sum(run_class(r) in ('PASS', 'FLAKY') for r in runs), 'PASS')):
        out.append(f'<div class="kpi c-{cls}"><b style="color:var(--c)">{_e(val)}</b><span>{_e(label)}</span></div>')
    out.append('</div><p class="muted">Pass rate excludes INFRA (the runner lost the case before the test could '
               'judge it) and MISSING.</p>')
    out.append('<h2>Per case</h2><div class="scroll"><table><tr><th>Case</th><th>Pass rate</th><th></th><th>PASS</th>'
               '<th>Retried</th><th>TEST</th><th>INFRA</th><th>Median pass time</th><th>Failing steps</th></tr>')
    for n in names:
        s = per_case[n]
        bar = ''.join(f'<i class="c-{k}" style="width:{100 * s[k] / s["runs"]:.1f}%;background:var(--c)"></i>'
                      for k in CLASSES if s[k])
        out.append(f'<tr><td>{_e(s["label"])}</td><td class="num">{_e(s["pass_rate"]) if s["pass_rate"] is not None else "–"}%</td>'
                   f'<td><div class="bar">{bar}</div></td><td class="num">{s["PASS"]}</td><td class="num">{s["FLAKY"]}</td>'
                   f'<td class="num">{s["TEST"]}</td><td class="num">{s["INFRA"]}</td>'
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
               '<th>Source</th><th>Result</th><th>Cases</th><th>Wall time</th></tr>')
    for r in runs:
        rc = run_class(r)
        passed = sum(c['cls'] in ('PASS', 'FLAKY') for c in r['cases'])
        label = LABEL.get(rc, 'NO DATA')
        out.append(f'<tr><td class="mono"><a href="{_run_url(repo, r["id"])}">#{r["id"]} ↗</a></td>'
                   f'<td class="mono">{_e(r["created_at"].replace("T", " ")[:16])}</td><td>{_e(r["event"])}</td>'
                   f'<td class="mono">{_e(r["branch"])}</td><td class="mono">{_e(r["source"])}</td>'
                   f'<td><span class="pill c-{rc}">{_e(label)}</span></td><td class="num">{passed}/{len(r["cases"])}</td>'
                   f'<td class="num">{_dur(r["total_s"])}</td></tr>')
    out.append('</table></div>')
    if runs and runs[0]['cases']:
        out.append('<h2>Emulators (latest run)</h2><div class="scroll"><table><tr><th>Case</th><th>AVD</th><th>API</th>'
                   '<th>Image</th><th>Profile</th><th>Screen</th><th>AVD RAM / cores</th><th>Locale</th><th>ABI</th><th>Runner</th><th>CPU / RAM</th><th>KVM</th><th>Boot</th>'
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
               'dependency download, build, emulator, network, launch) · MISSING = case file absent · CANCELLED = run '
               'stopped before the case reported.</footer>')
    out.append('</main></body></html>')
    return '\n'.join(out)


def _matrix_case(run):
    """Name of the case that spans several configurations in a run, or None."""
    names = [c['name'] for c in run['cases'] if c['device'].get('config')]
    return next((n for n in dict.fromkeys(names) if names.count(n) > 1), None)


def render_matrix(runs):
    """API x tier grid of the newest run that has matrix shards: class, locale, reply time per turn."""
    run = next((r for r in runs if _matrix_case(r)), None)
    if not run:
        return []
    name = _matrix_case(run)
    grid = {c['device']['config']: c for c in run['cases'] if c['name'] == name and c['device'].get('config')}
    out = [f'<h2>Configuration matrix · {_e(name)} · run #{run["id"]}</h2><div class="scroll"><table><tr><th>API</th>'
           + ''.join(f'<th>{_e(t)}</th>' for t in TIERS) + '</tr>']
    for api in sorted({int(k.split('-')[0][1:]) for k in grid}):
        out.append(f'<tr><td class="mono">{api}</td>')
        for tier in TIERS:
            c = next((v for k, v in grid.items() if k.startswith(f'a{api}-{tier}-')), None)
            if not c:
                out.append('<td class="cell c-NONE">·</td>')
                continue
            times = ' '.join(f'{t["seconds"]}s' if t['status'] == 'ok' else t['status'] for t in c.get('turns', [])) or '–'
            step = f' {c["step"]}' if c['cls'] in ('TEST', 'INFRA') and c['step'] != '-' else ''
            out.append(f'<td><span class="pill c-{c["cls"]}">{_e(LABEL[c["cls"]] + step)}</span> '
                       f'<span class="mono">{_e(c["device"].get("locale", "?"))}</span><br>'
                       f'<span class="mono muted">{_e(times)}</span></td>')
        out.append('</tr>')
    out.append('</table></div>')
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


# --------------------------------------------------------------------------------------------- fetch

def _gh(args):
    return subprocess.run(['gh'] + args, check=True, capture_output=True, text=True).stdout


def fetch(repo, out, limit):
    if not _ok(repo, REPO_RE):
        raise SystemExit('invalid repo')
    listing = json.loads(_gh(['api', f'repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page=100&status=completed']))
    picked = 0
    for r in listing.get('workflow_runs', []):
        if picked >= limit:
            break
        if r.get('conclusion') == 'skipped' or r.get('event') == 'push' and r.get('conclusion') != 'success':
            continue
        run_id = _int(r.get('id'), 10 ** 15)
        if not run_id:
            continue
        folder = os.path.join(out, str(run_id))
        os.makedirs(folder, exist_ok=True)
        got = False
        for name in ('detox-android-report', 'detox-android-junit'):
            if subprocess.run(['gh', 'run', 'download', str(run_id), '-R', repo, '-n', name, '-D', folder],
                              capture_output=True).returncode == 0:
                got = True
                break
        if not got and r.get('conclusion') == 'cancelled':
            continue  # cancelled before any result: nothing to show
        try:
            start = datetime.strptime(r.get('run_started_at') or r['created_at'], '%Y-%m-%dT%H:%M:%SZ')
            end = datetime.strptime(r['updated_at'], '%Y-%m-%dT%H:%M:%SZ')
            duration = int((end - start).total_seconds())
        except (KeyError, ValueError):
            duration = 0
        meta = {k: r.get(k) for k in ('id', 'created_at', 'event', 'conclusion', 'head_branch')}
        meta['duration_s'] = duration
        with open(os.path.join(folder, 'meta.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f)
        picked += 1
    print(f'fetched {picked} runs')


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
    names, per_case, totals = stats(runs)
    with open(os.path.join(a.out, 'data.json'), 'w', encoding='utf-8') as fh:
        json.dump({'generated': generated, 'nightly': nightly, 'per_case': per_case, 'totals': totals,
                   'runs': runs}, fh, indent=1)
    print(f'built dashboard from {len(runs)} runs')
    return 0


if __name__ == '__main__':
    sys.exit(main())
