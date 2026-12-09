#!/usr/bin/env python3
"""Run a checksum-pinned private test bundle without publishing its output."""
import hashlib
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.parse
import urllib.error
import zipfile
import xml.etree.ElementTree as ET


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def private_open(url, token='', email=''):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('invalid private URL')
    request = urllib.request.Request(url)
    if token:
        if email:
            if parsed.hostname != 'api.bitbucket.org':
                raise ValueError('Basic source auth requires supported source API')
            credential = base64.b64encode((email + ':' + token).encode()).decode()
            request.add_header('Authorization', 'Basic ' + credential)
        else:
            request.add_header('Authorization', 'Bearer ' + token)
        if parsed.hostname == 'firebaseappdistribution.googleapis.com' and os.environ.get('FIREBASE_QUOTA_PROJECT'):
            request.add_header('x-goog-user-project', os.environ['FIREBASE_QUOTA_PROJECT'])
    return urllib.request.build_opener(NoRedirect).open(request, timeout=90)


def download(url, destination, digest, token='', email=''):
    if not re.fullmatch('[a-fA-F0-9]{64}', digest):
        raise ValueError('invalid checksum')
    response_context = private_open(url, token, email) if email else private_open(url, token)
    with response_context as response, destination.open('wb') as output:
        total = 0
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > 2 * 1024**3:
                raise ValueError('download too large')
            output.write(chunk)
    with destination.open('rb') as content:
        actual = hashlib.file_digest(content, 'sha256').hexdigest()
    if actual.lower() != digest.lower():
        raise ValueError('checksum mismatch')


def firebase_apk(destination):
    name = os.environ.get('FIREBASE_RELEASE_NAME', '')
    token = os.environ.get('FIREBASE_ACCESS_TOKEN', '')
    digest = os.environ.get('PRIVATE_APK_SHA256', '')
    if not re.fullmatch(r'projects/[0-9]+/apps/[A-Za-z0-9:._-]+/releases/[A-Za-z0-9_-]+', name) or not token:
        raise ValueError('missing exact release or authentication')
    # Read only the explicitly selected release; never choose latest or scrape local auth.
    print('Private APK release retrieval started.', flush=True)
    with private_open('https://firebaseappdistribution.googleapis.com/v1/' + name, token) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('release response too large')
    release = json.loads(raw)
    if release.get('name') != name:
        raise ValueError('wrong release')
    print('Private release metadata verified.', flush=True)
    # The API returns a signed binary URI. Never send the OAuth bearer to that host.
    download(release['binaryDownloadUri'], destination, digest)
    print('Private APK checksum verified.', flush=True)
    check_apk(destination)
    print('Private APK hosted ABI and embedded bundle verified.', flush=True)


def check_apk(destination):
    with zipfile.ZipFile(destination) as apk:
        names = apk.namelist()
        if not any(n.startswith('lib/x86_64/') and n.endswith('.so') for n in names):
            raise ValueError('APK lacks hosted emulator ABI')
        if not any(n.startswith('assets/') and n.endswith('.bundle') for n in names):
            raise ValueError('APK lacks embedded JavaScript')


def source_auth_crosscheck(url, token, email):
    """Compare supported clients without emitting credentials, URLs, or response content."""
    if not email:
        return
    with tempfile.TemporaryDirectory(prefix='private-auth-') as folder:
        root = Path(folder)
        for label, endpoint in (('source', url), ('identity', 'https://api.bitbucket.org/2.0/user')):
            settings = root / 'curl.conf'
            settings.write_text('\n'.join([
                'url = ' + json.dumps(endpoint), 'user = ' + json.dumps(email + ':' + token),
                'output = ' + json.dumps(str(root / 'response')), 'write-out = "%{http_code}"',
                'silent', 'show-error', 'max-time = 30', 'max-filesize = 1048576', 'proto = "=https"'
            ]))
            settings.chmod(0o600)
            env = {key: value for key, value in os.environ.items()
                   if key not in ('PRIVATE_SOURCE_TOKEN', 'PRIVATE_SOURCE_EMAIL', 'PRIVATE_SOURCE_MANIFEST_JSON')}
            result = subprocess.run(['curl', '--config', str(settings)], env=env,
                                    capture_output=True, timeout=40)
            code = result.stdout.decode().strip()
            if not re.fullmatch('[0-9]{3}', code):
                code = 'unavailable'
            print('Private source auth supported-client ' + label + ' HTTP status: ' + code)


def fetch_private_sources(destination):
    """Read checksum-pinned files with repository-read auth; never export local SSH keys."""
    manifest = json.loads(os.environ.get('PRIVATE_SOURCE_MANIFEST_JSON', '{}'))
    token = os.environ.get('PRIVATE_SOURCE_TOKEN', '').strip()
    email = os.environ.get('PRIVATE_SOURCE_EMAIL', '').strip()
    commit = manifest.get('commit', '')
    files = manifest.get('files', [])
    if not token or not re.fullmatch('[a-f0-9]{40}', commit) or not files:
        raise ValueError('missing approved private source configuration')
    paths = []
    for entry in files:
        url = urllib.parse.urlsplit(entry['url'])
        if url.scheme != 'https' or url.hostname != 'api.bitbucket.org' or ('/src/' + commit + '/') not in url.path:
            raise ValueError('source must use pinned supported repository API')
        target = (destination / entry['path']).resolve()
        if not target.is_relative_to(destination.resolve()) or target.suffix not in ('.yaml', '.yml'):
            raise ValueError('unsafe source path')
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if email:
                download(entry['url'], target, entry['sha256'], token, email)
            else:
                download(entry['url'], target, entry['sha256'], token)
        except urllib.error.HTTPError as error:
            print('Private source retrieval HTTP status: ' + str(error.code))
            if error.code == 401:
                source_auth_crosscheck(entry['url'], token, email)
            raise
        except ValueError:
            print('Private source retrieval integrity check failed.')
            raise
        if target.stat().st_size > 1024 * 1024:
            raise ValueError('source flow too large')
        paths.append(target)
    print('Private pinned source retrieval passed: ' + str(len(paths)) + ' files.')
    return paths


def source_check_only():
    """Explicit syntax/retrieval check, never reported as app E2E."""
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='private-source-') as folder:
        paths = fetch_private_sources(Path(folder))
        config = json.loads(os.environ.get('PRIVATE_GUEST_CONFIG_JSON', '{}'))
        compatibility = config.get('legacy_wait_compatibility', False)
        env = {key: value for key, value in os.environ.items()
               if key not in ('PRIVATE_SOURCE_TOKEN', 'PRIVATE_SOURCE_EMAIL', 'PRIVATE_SOURCE_MANIFEST_JSON')}
        for index, path in enumerate(paths, 1):
            path.write_text(adapt_visible_feedback(adapt_home_readiness(path.read_text(), config), config))
            if compatibility:
                original = path.read_text()
                adapted = adapt_legacy_waits(original)
                if adapted != original:
                    path.write_text(adapted)
                    print('Private source scenario ' + str(index) + ': duration-preserving legacy hold compatibility applied.')
            result = subprocess.run(['maestro', 'check-syntax', str(path)],
                                    env=env, capture_output=True, timeout=60)
            if result.returncode:
                print('Private source syntax check failed for scenario ' + str(index) + '; no app scenario ran.')
                raise ValueError('private syntax failed')
    print('Private source retrieval/syntax check passed; no app scenarios ran.')


def guest_commands(config):
    """Use the app's normal guest entry and optional onboarding skip, then assert readiness."""
    required = ('app_id', 'welcome_id', 'guest_button_id', 'onboarding_skip_id', 'home_id', 'ready_control_id')
    if not all(isinstance(config.get(key), str) and config[key] for key in required):
        raise ValueError('missing approved guest configuration')
    name_steps = []
    if all(config.get(key) for key in ('name_input_id', 'name_submit_id', 'guest_display_name')):
        name_steps = [{'runFlow': {'when': {'visible': {'id': config['name_input_id']}}, 'commands': [
            {'tapOn': {'id': config['name_input_id']}}, {'inputText': config['guest_display_name']},
            'hideKeyboard', {'tapOn': {'id': config['name_submit_id']}}
        ]}}]
    home_ready = ({'id': config['ready_control_id'], 'enabled': True}
                  if config.get('home_readiness_compatibility') else {'id': config['home_id']})
    return [
        {'launchApp': {'clearState': True, 'permissions': {'all': 'allow'}}},
        {'extendedWaitUntil': {'visible': {'id': config['welcome_id']}, 'timeout': 90000}},
        {'tapOn': {'id': config['guest_button_id'], 'retryTapIfNoChange': True, 'waitToSettleTimeoutMs': 0}},
        {'retry': {'maxRetries': 12, 'commands': name_steps + [
            {'runFlow': {'when': {'visible': {'id': config['onboarding_skip_id']}}, 'commands': [
                {'tapOn': {'id': config['onboarding_skip_id'], 'waitToSettleTimeoutMs': 0}},
                'waitForAnimationToEnd']}},
            {'extendedWaitUntil': {'visible': home_ready, 'timeout': 15000}}
        ]}},
        {'retry': {'maxRetries': 6, 'commands': name_steps + [
            {'runFlow': {'when': {'visible': {'id': config['onboarding_skip_id']}}, 'commands': [
                {'tapOn': {'id': config['onboarding_skip_id'], 'waitToSettleTimeoutMs': 0}},
                'waitForAnimationToEnd']}},
            {'extendedWaitUntil': {'visible': {'id': config['ready_control_id'], 'enabled': True}, 'timeout': 10000}}
        ]}},
        {'assertVisible': home_ready}
    ]


def feature_prerequisite_commands(config, selected):
    """Finish authorized first-use guides through normal entry/skip/close UI only."""
    features = config.get('feature_prerequisites', {}).get(str(selected), [])
    if not features:
        return []
    # Initial readiness can time out before the original bootstrap later recovers.
    # Recover only through ordinary Welcome/name/Skip UI, then require full Home readiness.
    home_commands = guest_commands(config)[3]['retry']['commands']
    close_existing = [
        {'runFlow': {'when': {'visible': {'id': feature['close_id'], 'enabled': True}}, 'commands': [
            {'tapOn': {'id': feature['close_id'], 'waitToSettleTimeoutMs': 0}}]}}
        for feature in features
    ]
    home_commands = home_commands[:-1] + close_existing + home_commands[-1:]
    steps = [{'retry': {'maxRetries': 12, 'commands': [
        {'runFlow': {'when': {'visible': {'id': config['welcome_id']}}, 'commands': [
            {'tapOn': {'id': config['guest_button_id'], 'retryTapIfNoChange': True, 'waitToSettleTimeoutMs': 0}}]}}
    ] + home_commands}}]
    for feature in features:
        if not all(isinstance(feature.get(key), str) and feature[key] for key in ('entry_id', 'panel_id', 'close_id')):
            raise ValueError('missing normal feature prerequisite configuration')
        steps.extend([
            {'extendedWaitUntil': {'visible': {'id': feature['entry_id'], 'enabled': True}, 'timeout': 90000}},
            {'tapOn': {'id': feature['entry_id'], 'waitToSettleTimeoutMs': 0}},
            {'extendedWaitUntil': {'visible': {'id': feature['panel_id']}, 'timeout': 30000}},
            {'retry': {'maxRetries': 12, 'commands': [
                {'runFlow': {'when': {'visible': {'id': config['onboarding_skip_id']}}, 'commands': [
                    {'tapOn': {'id': config['onboarding_skip_id'], 'waitToSettleTimeoutMs': 0}}]}},
                {'runFlow': {'when': {'visible': {'id': feature['close_id'], 'enabled': True}}, 'commands': [
                    {'tapOn': {'id': feature['close_id'], 'waitToSettleTimeoutMs': 0}}]}},
                {'extendedWaitUntil': {'visible': {'id': config['ready_control_id'], 'enabled': True}, 'timeout': 15000}},
                {'extendedWaitUntil': {'notVisible': {'id': feature['panel_id']}, 'timeout': 15000}}
            ]}}
        ])
    return steps


def private_failure_labels(output, config):
    """Export only bounded command/selector-role labels, never private command values."""
    def labels(value):
        if isinstance(value, dict):
            return ([v for k, v in value.items() if k == 'label' and isinstance(v, str)]
                    + [s for v in value.values() for s in labels(v)])
        if isinstance(value, list):
            return [s for v in value for s in labels(v)]
        return []
    probe = lambda label: re.fullmatch(r'ck-9[0-9]{2}', label)
    records = []
    for path in output.rglob('commands.json'):
        records.extend(json.loads(path.read_text()))
    records.sort(key=lambda r: r.get('metadata', {}).get('sequenceNumber', -1))
    # Optional after-flow probes ('ck-9NN', status WARNED/FAILED) name overlays still on screen.
    probes = []
    for r in records:
        if r.get('metadata', {}).get('status') in ('FAILED', 'WARNED'):
            probes.extend(l for l in labels(r.get('command', {})) if probe(l) and l not in probes)
    failed = [r for r in records if r.get('metadata', {}).get('status') == 'FAILED'
              and not any(probe(l) for l in labels(r.get('command', {})))]
    if not failed:
        return 'no-failed-command-record; probes=' + (','.join(probes) or 'none')
    record = failed[-1]
    command = record.get('command', {})
    kind = next(iter(command), 'unknown')
    allowed_kinds = {'assertConditionCommand', 'tapOnElement', 'launchAppCommand', 'retryCommand', 'runFlowCommand'}
    kind = kind if kind in allowed_kinds else 'other'
    def strings(value):
        if isinstance(value, dict):
            return [s for v in value.values() for s in strings(v)]
        if isinstance(value, list):
            return [s for v in value for s in strings(v)]
        return [value] if isinstance(value, str) else []
    values = strings(command)
    allowed_roles = ('welcome_id', 'guest_button_id', 'onboarding_skip_id', 'home_id', 'ready_control_id')
    roles = [key for key in allowed_roles if config.get(key) in values]
    roles.extend(key for key, value in config.get('case_diagnostic_ids', {}).items()
                 if re.fullmatch(r'(fixture|checkpoint)_[0-9]+', key) and value in values)
    # Flows may tag steps with neutral 'ck-NN' labels; only that exact shape is exported.
    steps = [l for l in labels(command) if re.fullmatch(r'ck-[0-9]{2,3}', l)]
    return ('failed-command=' + kind + '; selector-role=' + (','.join(roles) or 'unclassified')
            + '; step=' + (steps[0] if steps else 'unlabeled')
            + '; probes=' + (','.join(probes) or 'none'))


def observed_case_roles(serial, config):
    """Inspect only approved selector-role presence/enabled flags, never export UI content."""
    subprocess.run(['adb', '-s', serial, 'shell', 'uiautomator', 'dump', '/sdcard/private-case.xml'],
                   capture_output=True, timeout=30, check=True)
    result = subprocess.run(['adb', '-s', serial, 'shell', 'cat', '/sdcard/private-case.xml'],
                            capture_output=True, timeout=15, check=True)
    nodes = list(ET.fromstring(result.stdout).iter('node'))
    size = subprocess.run(['adb', '-s', serial, 'shell', 'wm', 'size'], capture_output=True, timeout=15)
    dimensions = re.findall(rb'(?:Physical|Override) size: ([0-9]+)x([0-9]+)', size.stdout)
    viewport = tuple(map(int, dimensions[-1])) if dimensions else None
    roles = dict(config.get('case_diagnostic_ids', {}))
    roles.update({key: config[key] for key in ('home_id', 'ready_control_id')})
    observed = []
    for role, identifier in roles.items():
        if not re.fullmatch(r'(fixture_[0-9]+|checkpoint_[0-9]+|home_id|ready_control_id)', role):
            continue
        matching = [node for node in nodes if node.get('resource-id') in (identifier, config['app_id'] + ':id/' + identifier)]
        if matching:
            rectangles = [tuple(map(int, re.fullmatch(r'\[(-?[0-9]+),(-?[0-9]+)\]\[(-?[0-9]+),(-?[0-9]+)\]', node.get('bounds', '')).groups()))
                          for node in matching if re.fullmatch(r'\[(-?[0-9]+),(-?[0-9]+)\]\[(-?[0-9]+),(-?[0-9]+)\]', node.get('bounds', ''))]
            area = any(right > left and bottom > top for left, top, right, bottom in rectangles)
            inside = (str(any(right > max(left, 0) and bottom > max(top, 0) and left < viewport[0]
                              and top < viewport[1] for left, top, right, bottom in rectangles))
                      if viewport else 'unknown')
            observed.append(role + ':enabled=' + str(any(node.get('enabled') == 'true' for node in matching))
                            + ';area=' + str(area) + ';viewport=' + inside)
    return ','.join(observed) or 'none-of-configured-roles'


def adapt_visible_feedback(text, config):
    """Use explicitly audited equivalent product confirmation for a legacy visibility hook."""
    for feedback in config.get('visible_success_feedback', []):
        marker, message = feedback['marker_id'], feedback['text']
        if not re.fullmatch(r'[A-Za-z0-9_.:-]+', marker) or not isinstance(message, str) or not 0 < len(message) <= 160:
            raise ValueError('invalid equivalent feedback configuration')
        pattern = re.compile(r"""(?m)^(?P<indent> +)visible:\n(?P<child> +)id: ['"]?"""
                             + re.escape(marker) + r"""['"]?[ \t]*$""")
        text = pattern.sub(lambda match: match.group('indent') + 'visible:\n'
                           + match.group('child') + 'text: ' + json.dumps('^' + re.escape(message) + '$'), text)
    return text


def adapt_home_readiness(text, config):
    """Replace only an opted-in tiny marker visibility assertion with its usable control."""
    if not config.get('home_readiness_compatibility'):
        return text
    marker, control = config['home_id'], config['ready_control_id']
    if not all(re.fullmatch(r'[A-Za-z0-9_.:-]+', value) for value in (marker, control)):
        raise ValueError('unsupported readiness identifier')
    pattern = re.compile(r"""(?m)^(?P<indent> +)visible:\n(?P<child> +)id: ['"]?"""
                         + re.escape(marker) + r"""['"]?[ \t]*$""")
    return pattern.sub(lambda match: match.group('indent') + 'visible:\n'
                       + match.group('child') + 'id: ' + json.dumps(control) + '\n'
                       + match.group('child') + 'enabled: true', text)


def adapt_legacy_waits(text):
    """Preserve legacy timed overlay holds with supported timed visibility assertions."""
    pattern = re.compile(r'(?m)^- wait:\n    millis: ([0-9]+)\s*$')
    def replace(match):
        previous = list(re.finditer(r'- extendedWaitUntil:\n    visible:\n      id: ([^\n]+)\n    timeout: [0-9]+', text[:match.start()]))
        if not previous:
            raise ValueError('timed hold lacks preceding visible assertion')
        identifier = previous[-1].group(1).strip().strip("'\"")
        millis = int(match.group(1))
        if not re.fullmatch(r'[A-Za-z0-9_.:-]+', identifier) or not 0 < millis <= 15000:
            raise ValueError('unsupported legacy timed hold')
        return ('- evalScript: ' + json.dumps('${output.legacyHoldUntil = Date.now() + ' + str(millis) + '}')
                + '\n- repeat:\n    while:\n      true: '
                + json.dumps('${Date.now() < output.legacyHoldUntil}')
                + '\n    commands:\n      - assertVisible:\n          id: ' + json.dumps(identifier) + '\n')
    return pattern.sub(replace, text)


def guest_verification(originals=False):
    os.umask(0o077)
    config = json.loads(os.environ.get('PRIVATE_GUEST_CONFIG_JSON', '{}'))
    commands = guest_commands(config)
    with tempfile.TemporaryDirectory(prefix='private-guest-') as folder:
        root = Path(folder)
        # Original source must come from the approved private read path, not public code.
        sources = list(enumerate(fetch_private_sources(root / 'source'), 1)) if originals else []
        selected = int(os.environ.get('PRIVATE_SCENARIO_INDEX', '0'))
        if selected:
            if selected not in {index for index, _ in sources}:
                raise ValueError('invalid original scenario index')
            sources = [(index, path) for index, path in sources if index == selected]
        for index, path in sources:
            path.write_text(adapt_visible_feedback(adapt_home_readiness(path.read_text(), config), config))
        if config.get('legacy_wait_compatibility'):
            for index, path in sources:
                original = path.read_text()
                adapted = adapt_legacy_waits(original)
                if adapted != original:
                    path.write_text(adapted)
                    print('Private original scenario ' + str(index) + ': legacy timed holds adapted without reducing duration.')
        apk = root / 'app.apk'
        firebase_apk(apk)
        with (root / 'private.log').open('wb') as log:
            result = subprocess.run(['adb', 'devices'], capture_output=True, text=True, check=True, timeout=30)
            devices = [line.split()[0] for line in result.stdout.splitlines()
                       if re.fullmatch(r'emulator-[0-9]+\s+device', line)]
            if len(devices) != 1:
                raise ValueError('expected one disposable emulator')
            serial = devices[0]
            subprocess.run(['adb', '-s', serial, 'install', '-r', str(apk)],
                           stdout=log, stderr=log, check=True, timeout=180)
            env = dict(os.environ, MAESTRO_APP_ID=config['app_id'])
            for key in ('FIREBASE_ACCESS_TOKEN', 'PRIVATE_SOURCE_TOKEN', 'PRIVATE_SOURCE_EMAIL', 'PRIVATE_SOURCE_MANIFEST_JSON'):
                env.pop(key, None)

            def run_case(name, steps):
                print('Private case started: ' + name, flush=True)
                target = root / (name + '.yaml')
                target.write_text('appId: ' + json.dumps(config['app_id']) + '\n---\n' + json.dumps(steps))
                output = root / name
                output.mkdir()
                report = output / 'report.xml'
                try:
                    result = subprocess.run(['maestro', '--udid', serial, 'test', '--format', 'JUNIT',
                                             '--output', str(report), '--test-output-dir', str(output),
                                             '--debug-output', str(output), str(target)],
                                            env=env, stdout=log, stderr=log, timeout=480)
                except subprocess.TimeoutExpired:
                    return False
                if result.returncode or not report.is_file():
                    return False
                cases = list(ET.parse(report).getroot().iter('testcase'))
                return bool(cases) and not any(c.find(tag) is not None for c in cases
                                              for tag in ('failure', 'error', 'skipped'))

            setup_name = 'guest-setup'
            setup_passed = run_case(setup_name, commands)
            if not setup_passed and private_failure_labels(root / setup_name, config).startswith('failed-command=launchAppCommand'):
                try:
                    alive = subprocess.run(['adb', '-s', serial, 'shell', 'pidof', config['app_id']],
                                           env=env, capture_output=True, timeout=15)
                    if not alive.stdout.strip():
                        resolved = subprocess.run(['adb', '-s', serial, 'shell', 'cmd', 'package', 'resolve-activity',
                                                   '--brief', '-a', 'android.intent.action.MAIN',
                                                   '-c', 'android.intent.category.LAUNCHER', config['app_id']],
                                                  env=env, capture_output=True, timeout=30, check=True)
                        components = [line for line in resolved.stdout.decode().splitlines()
                                      if re.fullmatch(re.escape(config['app_id']) + r'/[A-Za-z0-9_.$]+', line)]
                        if len(components) == 1:
                            subprocess.run(['adb', '-s', serial, 'shell', 'am', 'start', '-W', '-a',
                                            'android.intent.action.MAIN', '-c', 'android.intent.category.LAUNCHER',
                                            '-n', components[0]], env=env, stdout=log, stderr=log,
                                           check=True, timeout=90)
                            print('Normal Android launcher recovery attempted; all guest UI assertions remain required.')
                            setup_name = 'guest-recovery'
                            setup_passed = run_case(setup_name, commands[1:])
                except (subprocess.SubprocessError, OSError):
                    print('Normal Android launcher recovery unavailable.')
            if not setup_passed:
                print('Private guest diagnostic: ' + private_failure_labels(root / setup_name, config))
                try:
                    dump = subprocess.run(['adb', '-s', serial, 'shell', 'uiautomator', 'dump', '/sdcard/private-guest-window.xml'],
                                          stdout=log, stderr=log, timeout=30)
                    if dump.returncode == 0:
                        ui = subprocess.run(['adb', '-s', serial, 'shell', 'cat', '/sdcard/private-guest-window.xml'],
                                            capture_output=True, timeout=15).stdout.decode()
                        identifiers = {n.get('resource-id') for n in ET.fromstring(ui).iter('node')}
                        roles = ('welcome_id', 'onboarding_skip_id', 'home_id', 'ready_control_id')
                        observed = [key for key in roles if config[key] in identifiers or config['app_id'] + ':id/' + config[key] in identifiers]
                        print('Private guest observed roles: ' + (','.join(observed) or 'none-of-configured-roles'))
                        for role, identifier in config.get('diagnostic_ids', {}).items():
                            if re.fullmatch('[a-z_]{1,40}', role) and (identifier in identifiers or config['app_id'] + ':id/' + identifier in identifiers):
                                print('Private guest diagnostic role present: ' + role)
                        packages = {n.get('package') for n in ET.fromstring(ui).iter('node')}
                        print('Private guest target app nodes present: ' + str(config['app_id'] in packages))
                        print('Private guest system ANR dialog: ' + str(bool(identifiers & {'android:id/aerr_close', 'android:id/aerr_wait'})))
                    alive = subprocess.run(['adb', '-s', serial, 'shell', 'pidof', config['app_id']],
                                           capture_output=True, timeout=15)
                    print('Private guest process alive: ' + str(bool(alive.stdout.strip())))
                    state = subprocess.run(['adb', '-s', serial, 'get-state'], capture_output=True, timeout=15)
                    print('Hosted emulator connected: ' + str(state.returncode == 0 and state.stdout.strip() == b'device'))
                    kernel = subprocess.run(['sudo', '-n', 'dmesg', '--notime'], capture_output=True, timeout=15)
                    text = kernel.stdout.decode(errors='replace')
                    print('Hosted kernel OOM-kill observed: ' + str('Out of memory: Killed process' in text))
                    print('Hosted emulator OOM-kill observed: ' + str(bool(re.search(r'Killed process[^\n]*qemu', text))))
                    print('Hosted kernel emulator fault observed: ' + str(bool(re.search(r'qemu[^\n]*(segfault|general protection fault)', text, re.IGNORECASE))))
                except (subprocess.SubprocessError, ET.ParseError, OSError):
                    print('Private guest state snapshot unavailable; original bootstrap remains eligible.')
                print('Private guest initialization/onboarding readiness failed before original execution.')
                if not originals:
                    raise ValueError('guest setup failed')
                print('Attempting original scenarios with their own authorized guest/onboarding bootstrap.')
            else:
                print('Private guest initialization/onboarding/Home readiness passed (actual Maestro assertions).')
            prerequisites = feature_prerequisite_commands(config, selected)
            if prerequisites:
                ready = run_case('feature-prerequisite', prerequisites)
                print('Private normal first-use prerequisite: ' + ('PASS' if ready else 'FAIL'))
                if not ready:
                    print('Private prerequisite diagnostic: ' + private_failure_labels(root / 'feature-prerequisite', config))
            failures = []
            for index, path in sources:
                # A selected matrix case already has its own fresh guest; preserve established runtime readiness.
                steps = ([] if selected else [{'launchApp': {'clearState': False}}]) + [{'runFlow': {'file': str(path)}}]
                passed = run_case('original-' + str(index), steps)
                print('Private original scenario ' + str(index) + ': ' + ('PASS' if passed else 'FAIL'))
                if not passed:
                    case_config = dict(config, case_diagnostic_ids=config.get('scenario_diagnostic_ids', {}).get(str(index), {}))
                    print('Private original scenario ' + str(index) + ' diagnostic: '
                          + private_failure_labels(root / ('original-' + str(index)), case_config))
                    try:
                        print('Private original observed roles: ' + observed_case_roles(serial, case_config))
                    except (subprocess.SubprocessError, ET.ParseError):
                        print('Private original role snapshot unavailable.')
                    failures.append(index)
            if failures:
                raise ValueError('original scenarios failed')
            if not originals:
                print('Guest setup only; original scenarios were not executed.')


def e2e_login_link(label):
    """Optional staging-only test account: returns a one-time login deep link, or '' when unset."""
    base = os.environ.get('E2E_API_URL', '').rstrip('/')
    key = os.environ.get('E2E_TEST_API_KEY', '')
    if not base or not key:
        return ''
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('invalid test API URL')
    request = urllib.request.Request(base + '/e2e/test-users/session-link', method='POST',
                                     data=json.dumps({'label': label}).encode(),
                                     headers={'Content-Type': 'application/json', 'X-E2E-Key': key})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=60) as response:
        raw = response.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError('test API response too large')
    body = json.loads(raw)
    data = body.get('data', body) if isinstance(body, dict) else {}
    link = data.get('deepLink', '') if isinstance(data, dict) else ''
    if not re.fullmatch(r'[a-z][a-z0-9+.-]*://login-email-verification\?token=[A-Za-z0-9%._-]+', link):
        raise ValueError('unexpected test API response')
    return link


def current_flows():
    """Run the updated, self-contained private flows (they launch the app themselves)."""
    os.umask(0o077)
    config = json.loads(os.environ.get('PRIVATE_GUEST_CONFIG_JSON', '{}'))
    app_id = config.get('app_id', '')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]+', app_id):
        raise ValueError('missing private app configuration')
    with tempfile.TemporaryDirectory(prefix='private-current-') as folder:
        root = Path(folder)
        sources = list(enumerate(fetch_private_sources(root / 'source'), 1))
        selected = int(os.environ.get('PRIVATE_SCENARIO_INDEX', '0'))
        if selected:
            sources = [(index, path) for index, path in sources if index == selected]
            if not sources:
                raise ValueError('invalid scenario index')
        apk = root / 'app.apk'
        firebase_apk(apk)
        result = subprocess.run(['adb', 'devices'], capture_output=True, text=True, check=True, timeout=30)
        devices = [line.split()[0] for line in result.stdout.splitlines()
                   if re.fullmatch(r'emulator-[0-9]+\s+device', line)]
        if len(devices) != 1:
            raise ValueError('expected one disposable emulator')
        serial = devices[0]
        env = dict(os.environ)
        for key in ('FIREBASE_ACCESS_TOKEN', 'PRIVATE_SOURCE_TOKEN', 'PRIVATE_SOURCE_EMAIL',
                    'PRIVATE_SOURCE_MANIFEST_JSON', 'E2E_TEST_API_KEY', 'E2E_API_URL'):
            env.pop(key, None)
        failures = []
        with (root / 'private.log').open('wb') as log:
            subprocess.run(['adb', '-s', serial, 'install', '-r', str(apk)],
                           stdout=log, stderr=log, check=True, timeout=180)
            # Warm-up: compile ahead of time and take the first (slowest) cold start outside the
            # measured cases; the first launch after install can hang past the flows' timeouts.
            subprocess.run(['adb', '-s', serial, 'shell', 'cmd', 'package', 'compile', '-m', 'speed-profile', '-f', app_id],
                           stdout=log, stderr=log, timeout=600)
            subprocess.run(['adb', '-s', serial, 'shell', 'monkey', '-p', app_id, '-c', 'android.intent.category.LAUNCHER', '1'],
                           stdout=log, stderr=log, timeout=60)
            time.sleep(90)
            subprocess.run(['adb', '-s', serial, 'shell', 'am', 'force-stop', app_id],
                           stdout=log, stderr=log, timeout=30)
            for index, path in sources:
                text = path.read_text()
                # A flow opts out of the test-account link (e.g. the onboarding-flow case).
                wants_link = 'E2E_LOGIN_LINK' in text and os.environ.get('PRIVATE_FORCE_GUEST') != 'true'
                link = ''
                if wants_link:
                    try:
                        link = e2e_login_link('case-' + str(index))
                    except urllib.error.HTTPError as error:
                        # Not deployed / disabled on this backend (404) or rejected: use the guest path.
                        print('Test-account link unavailable (HTTP ' + str(error.code) + '); falling back to fresh guest.')
                    except (urllib.error.URLError, ValueError, OSError):
                        print('Test-account link unavailable; falling back to fresh guest.')
                print('Private scenario ' + str(index) + ' started; start mode: '
                      + ('test-account link' if link else 'fresh guest'), flush=True)
                started = time.monotonic()
                for attempt in (1, 2):
                  output = root / ('case-' + str(index) + '-' + str(attempt))
                  output.mkdir()
                  report = output / 'report.xml'
                  passed = False
                  try:
                      run = subprocess.run(['maestro', '--udid', serial, 'test', '--format', 'JUNIT',
                                            '--output', str(report), '--test-output-dir', str(output),
                                            '--debug-output', str(output), '-e', 'MAESTRO_APP_ID=' + app_id,
                                            '-e', 'E2E_LOGIN_LINK=' + link, str(path)],
                                           env=env, stdout=log, stderr=log, timeout=2400)
                      if not run.returncode and report.is_file():
                          cases = list(ET.parse(report).getroot().iter('testcase'))
                          passed = bool(cases) and not any(c.find(tag) is not None for c in cases
                                                           for tag in ('failure', 'error', 'skipped'))
                  except subprocess.TimeoutExpired:
                      print('Private scenario ' + str(index) + ' timed out.')
                  # A cold start that hangs or fails to launch (emulator ANR) gets one clean retry.
                  if passed or attempt == 2:
                      break
                  label = private_failure_labels(output, {})
                  if 'step=ck-01;' not in label and 'failed-command=launchAppCommand' not in label:
                      break
                  print('Private scenario ' + str(index) + ': launch did not complete; retrying once.', flush=True)
                  subprocess.run(['adb', '-s', serial, 'shell', 'am', 'force-stop', app_id],
                                 capture_output=True, timeout=30)
                  if wants_link and link:
                      try:
                          link = e2e_login_link('case-' + str(index))
                      except (urllib.error.URLError, ValueError, OSError):
                          link = ''
                minutes = (time.monotonic() - started) / 60
                print('Private scenario ' + str(index) + ': ' + ('PASS' if passed else 'FAIL')
                      + ' in %.1f min' % minutes, flush=True)
                if not passed:
                    failures.append(index)
                    case_config = dict(config, case_diagnostic_ids=config.get('scenario_diagnostic_ids', {}).get(str(index), {}))
                    print('Private scenario ' + str(index) + ' diagnostic: '
                          + private_failure_labels(output, case_config))
                    try:
                        print('Private observed roles: ' + observed_case_roles(serial, case_config))
                        dump = subprocess.run(['adb', '-s', serial, 'shell', 'cat', '/sdcard/private-case.xml'],
                                              capture_output=True, timeout=15).stdout.decode()
                        identifiers = {n.get('resource-id') for n in ET.fromstring(dump).iter('node')}
                        print('Private system ANR dialog: ' + str(bool(identifiers & {'android:id/aerr_close', 'android:id/aerr_wait'})))
                        alive = subprocess.run(['adb', '-s', serial, 'shell', 'pidof', app_id],
                                               capture_output=True, timeout=15)
                        print('Private process alive: ' + str(bool(alive.stdout.strip())))
                    except (subprocess.SubprocessError, ET.ParseError, OSError):
                        print('Private role snapshot unavailable.')
        if failures:
            raise ValueError('scenarios failed')


def startup_only():
    """Limited install/launch/UI check; no business-flow or authentication claims."""
    os.umask(0o077)
    config = json.loads(os.environ.get('PRIVATE_STARTUP_CONFIG_JSON', '{}'))
    app = config.get('app_id', '')
    selector = config.get('ready_resource_id', '')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]+', app) or not selector:
        raise ValueError('missing private startup configuration')
    with tempfile.TemporaryDirectory(prefix='private-startup-') as folder:
        root = Path(folder)
        apk = root / 'app.apk'
        if os.environ.get('PRIVATE_APK_URL'):
            download(os.environ['PRIVATE_APK_URL'], apk, os.environ.get('PRIVATE_APK_SHA256', ''))
            check_apk(apk)
        else:
            firebase_apk(apk)
        with (root / 'private.log').open('wb') as log:
            def adb(*args):
                return subprocess.run(['adb', *args], stdout=subprocess.PIPE,
                                      stderr=log, check=True, timeout=180).stdout.decode()
            devices = [line.split()[0] for line in adb('devices').splitlines()
                       if re.fullmatch(r'emulator-[0-9]+\s+device', line)]
            if len(devices) != 1:
                raise ValueError('expected one disposable emulator')
            serial = devices[0]
            adb('-s', serial, 'install', '-r', str(apk))
            component = adb('-s', serial, 'shell', 'cmd', 'package', 'resolve-activity', '--brief', app).strip().splitlines()[-1]
            if not component.startswith(app + '/'):
                raise ValueError('unexpected application component')
            adb('-s', serial, 'shell', 'am', 'start', '-W', '-n', component)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                adb('-s', serial, 'shell', 'uiautomator', 'dump', '/sdcard/private-window.xml')
                ui = adb('-s', serial, 'shell', 'cat', '/sdcard/private-window.xml')
                ready = any(node.get('resource-id') in (selector, app + ':id/' + selector)
                            for node in ET.fromstring(ui).iter('node'))
                if ready and adb('-s', serial, 'shell', 'pidof', app).strip():
                    print('Private APK install/launch/UI check passed. Business scenarios were not executed.')
                    return
                time.sleep(2)
            raise ValueError('startup ready assertion timed out')


def validate_result(path):
    result = json.loads(Path(path).read_text())
    for key in ('tests', 'failures', 'skipped'):
        if type(result.get(key)) is not int or result[key] < 0:
            raise ValueError('invalid result')
    if result['tests'] == 0 or result['failures'] or result['skipped']:
        raise ValueError('tests failed, skipped, or absent')


def unpack(archive, destination):
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if sum(entry.file_size for entry in entries) > 4 * 1024**3:
            raise ValueError('bundle too large')
        for entry in entries:
            target = (destination / entry.filename).resolve()
            if not target.is_relative_to(destination.resolve()):
                raise ValueError('unsafe archive path')
            mode = entry.external_attr >> 16
            if mode & 0o170000 == 0o120000:
                raise ValueError('archive symlinks are forbidden')
        bundle.extractall(destination)
    if not (destination / 'run.sh').is_file():
        raise ValueError('missing entrypoint')


def main():
    os.umask(0o077)
    url = os.environ.get('PRIVATE_BUNDLE_URL', '')
    digest = os.environ.get('PRIVATE_BUNDLE_SHA256', '')
    if not url.startswith('https://') or not re.fullmatch('[a-fA-F0-9]{64}', digest):
        raise ValueError('configuration missing')
    extra_env = json.loads(os.environ.get('PRIVATE_TEST_ENV_JSON', '{}'))
    if not isinstance(extra_env, dict) or not all(
            re.fullmatch('[A-Z][A-Z0-9_]*', key) and isinstance(value, str)
            for key, value in extra_env.items()):
        raise ValueError('invalid test environment')
    with tempfile.TemporaryDirectory(prefix='private-test-') as folder:
        root = Path(folder)
        archive = root / 'bundle.zip'
        download(url, archive, digest, os.environ.get('PRIVATE_BUNDLE_TOKEN', ''))
        payload = root / 'payload'
        unpack(archive, payload)
        use_firebase = any(os.environ.get(k) for k in
                           ('FIREBASE_RELEASE_NAME', 'FIREBASE_ACCESS_TOKEN', 'PRIVATE_APK_SHA256'))
        apk = root / 'app.apk'
        if use_firebase:
            firebase_apk(apk)
        env = dict(os.environ)
        for key in ('PRIVATE_BUNDLE_URL', 'PRIVATE_BUNDLE_TOKEN', 'PRIVATE_TEST_ENV_JSON',
                    'FIREBASE_ACCESS_TOKEN', 'FIREBASE_RELEASE_NAME', 'FIREBASE_QUOTA_PROJECT', 'PRIVATE_APK_SHA256',
                    'PRIVATE_SOURCE_TOKEN', 'PRIVATE_SOURCE_EMAIL', 'PRIVATE_SOURCE_MANIFEST_JSON'):
            env.pop(key, None)
        env.update(extra_env)
        if use_firebase:
            env['PRIVATE_APK_PATH'] = str(apk)
        env['PRIVATE_RESULT_PATH'] = str(root / 'result.json')
        # Private entrypoint owns device setup, test invocation, and optional authenticated
        # upload of diagnostics to PRIVATE storage. No stdout/stderr or artifacts are public.
        with (root / 'private.log').open('wb') as log:
            result = subprocess.run(['bash', str(payload / 'run.sh')], cwd=payload,
                                    env=env, stdout=log, stderr=subprocess.STDOUT, timeout=1200)
        if result.returncode:
            raise ValueError('private entrypoint failed')
        validate_result(env['PRIVATE_RESULT_PATH'])
    print('Private smoke passed.')


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--apk-check-only']:
            os.umask(0o077)
            with tempfile.TemporaryDirectory(prefix='private-apk-check-') as folder:
                firebase_apk(Path(folder) / 'app.apk')
            print('Private APK retrieval/integrity check passed; no app scenarios ran.')
        elif sys.argv[1:] == ['--startup-only']:
            startup_only()
        elif sys.argv[1:] == ['--source-check-only']:
            source_check_only()
        elif sys.argv[1:] == ['--guest-setup-only']:
            guest_verification()
        elif sys.argv[1:] == ['--guest-originals']:
            guest_verification(originals=True)
        elif sys.argv[1:] == ['--current-flows']:
            current_flows()
        else:
            main()
    except urllib.error.HTTPError as error:
        print('Private retrieval HTTP status: ' + str(error.code), file=sys.stderr)
        sys.exit(1)
    except Exception:
        # Exception strings can contain private URLs, headers, paths, and test output.
        print('Private smoke failed. Check configuration or the approved private diagnostics channel.',
              file=sys.stderr)
        sys.exit(1)
