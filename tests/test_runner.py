import json
import base64
import io
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
import zipfile
from unittest.mock import patch

from runner import current_flows, e2e_login_link, adapt_home_readiness, adapt_visible_feedback, adapt_legacy_waits, fetch_private_sources, feature_prerequisite_commands, firebase_apk, guest_commands, guest_verification, observed_case_roles, private_failure_labels, private_open, source_auth_crosscheck, startup_only, unpack, validate_result


class RunnerTests(unittest.TestCase):
    def test_login_link_is_optional_and_needs_both_settings(self):
        with patch.dict(os.environ, {'E2E_API_URL': '', 'E2E_TEST_API_KEY': ''}):
            self.assertEqual(e2e_login_link('case-1'), '')
        with patch.dict(os.environ, {'E2E_API_URL': 'https://api.example.test/api', 'E2E_TEST_API_KEY': ''}):
            self.assertEqual(e2e_login_link('case-1'), '')

    def test_login_link_requires_https_and_sends_key_only_in_header(self):
        with patch.dict(os.environ, {'E2E_API_URL': 'http://api.example.test/api', 'E2E_TEST_API_KEY': 'k' * 40}):
            with self.assertRaises(ValueError):
                e2e_login_link('case-1')
        captured = {}

        class Opener:
            def open(self, request, timeout):
                captured['url'] = request.full_url
                captured['key'] = request.get_header('X-e2e-key')
                captured['body'] = json.loads(request.data)
                return io.BytesIO(json.dumps({'data': {'deepLink': 'app://login-email-verification?token=a.b-c%2B'}}).encode())

        with patch.dict(os.environ, {'E2E_API_URL': 'https://api.example.test/api/', 'E2E_TEST_API_KEY': 'k' * 40}), \
                patch('runner.urllib.request.build_opener', return_value=Opener()):
            self.assertEqual(e2e_login_link('case-2'), 'app://login-email-verification?token=a.b-c%2B')
        self.assertEqual(captured['url'], 'https://api.example.test/api/e2e/test-users/session-link')
        self.assertEqual(captured['key'], 'k' * 40)
        self.assertEqual(captured['body'], {'label': 'case-2'})
        self.assertNotIn('k' * 40, captured['url'])

    def test_login_link_rejects_unexpected_response(self):
        class Opener:
            def open(self, request, timeout):
                return io.BytesIO(json.dumps({'data': {'deepLink': 'https://evil.example/x'}}).encode())

        with patch.dict(os.environ, {'E2E_API_URL': 'https://api.example.test/api', 'E2E_TEST_API_KEY': 'k' * 40}), \
                patch('runner.urllib.request.build_opener', return_value=Opener()):
            with self.assertRaises(ValueError):
                e2e_login_link('case-1')

    def test_equivalent_feedback_changes_only_exact_visibility_hook_retaining_action_and_timeout(self):
        source = "- tapOn:\n    id: fixture\n- extendedWaitUntil:\n    visible:\n      id: 'legacy-confirmation'\n    timeout: 5000\n"
        config = {'visible_success_feedback': [{'marker_id': 'legacy-confirmation', 'text': 'Completed!'}]}
        result = adapt_visible_feedback(source, config)
        self.assertIn('text: "^Completed!$"', result)
        self.assertIn('timeout: 5000', result)
        self.assertIn('- tapOn:\n    id: fixture', result)
        self.assertEqual(adapt_visible_feedback(source, {}), source)


    def test_feature_prerequisite_uses_only_normal_ui_and_requires_enabled_close_and_panel_absence(self):
        config = {'app_id': 'example.generic.app', 'welcome_id': 'welcome', 'guest_button_id': 'guest', 'home_id': 'home-marker', 'onboarding_skip_id': 'skip', 'ready_control_id': 'home-ready', 'feature_prerequisites': {'4': [{'entry_id': 'entry', 'panel_id': 'panel', 'close_id': 'close'}]}}
        steps = feature_prerequisite_commands(config, 4)
        commands = steps[-1]['retry']['commands']
        self.assertEqual(commands[1]['runFlow']['when']['visible'], {'id': 'close', 'enabled': True})
        self.assertEqual(commands[-1]['extendedWaitUntil']['notVisible'], {'id': 'panel'})
        self.assertEqual(feature_prerequisite_commands(config, 2), [])
        self.assertEqual(steps[0]['retry']['commands'][0]['runFlow']['when']['visible'], {'id': 'welcome'})
        self.assertEqual(steps[0]['retry']['commands'][-1]['extendedWaitUntil']['visible']['id'], 'home-marker')
        self.assertEqual(steps[0]['retry']['commands'][-2]['runFlow']['when']['visible'], {'id': 'close', 'enabled': True})
        self.assertNotIn('launchApp', json.dumps(steps))
        self.assertNotIn('evalScript', json.dumps(steps))


    def test_normal_launcher_recovery_requires_failed_launch_and_absent_process(self):
        config = dict.fromkeys(('app_id', 'welcome_id', 'guest_button_id', 'onboarding_skip_id', 'home_id', 'ready_control_id'), 'example.test')
        for process_alive in (False, True):
            executed = []
            started = []
            def run(arguments, **kwargs):
                if arguments[:2] == ['adb', 'devices']:
                    return subprocess.CompletedProcess(arguments, 0, stdout='emulator-5554 device\n')
                if 'pidof' in arguments:
                    return subprocess.CompletedProcess(arguments, 0, stdout=b'123' if process_alive else b'')
                if 'resolve-activity' in arguments:
                    return subprocess.CompletedProcess(arguments, 0, stdout=b'example.test/.MainActivity\n')
                if 'am' in arguments:
                    started.append(arguments)
                    self.assertNotIn('PRIVATE_SOURCE_TOKEN', kwargs['env'])
                if 'uiautomator' in arguments:
                    raise subprocess.TimeoutExpired(arguments, 30)
                if arguments[0] == 'maestro':
                    name = Path(arguments[-1]).stem
                    executed.append(name)
                    if name == 'guest-setup':
                        return subprocess.CompletedProcess(arguments, 1)
                    if name == 'guest-recovery':
                        steps = json.loads(Path(arguments[-1]).read_text().split('---\n', 1)[1])
                        self.assertEqual(list(steps[0]), ['extendedWaitUntil'])
                    Path(arguments[arguments.index('--output') + 1]).write_text('<testsuite><testcase/></testsuite>')
                return subprocess.CompletedProcess(arguments, 0, stdout=b'')
            with tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / 'flow.yaml'
                source.write_text('appId: example.test\n---\n- assertVisible: generic\n')
                with patch.dict(os.environ, {'PRIVATE_GUEST_CONFIG_JSON': json.dumps(config), 'PRIVATE_SCENARIO_INDEX': '1', 'PRIVATE_SOURCE_TOKEN': 'test-secret'}, clear=True), patch('runner.fetch_private_sources', return_value=[source]), patch('runner.firebase_apk'), patch('runner.private_failure_labels', return_value='failed-command=launchAppCommand'), patch('runner.subprocess.run', side_effect=run):
                    guest_verification(originals=True)
            self.assertEqual(len(started), 0 if process_alive else 1)
            self.assertEqual('guest-recovery' in executed, not process_alive)
            self.assertEqual(executed[-1], 'original-1')


    def test_optional_snapshot_timeout_cannot_suppress_original_bootstrap(self):
        config = dict.fromkeys(('app_id', 'welcome_id', 'guest_button_id', 'onboarding_skip_id', 'home_id', 'ready_control_id'), 'generic-id')
        config['feature_prerequisites'] = {'1': [{'entry_id': 'entry', 'panel_id': 'panel', 'close_id': 'close'}]}
        executed = []
        def run(arguments, **kwargs):
            if arguments[:2] == ['adb', 'devices']:
                return subprocess.CompletedProcess(arguments, 0, stdout='emulator-5554 device\n')
            if 'uiautomator' in arguments:
                raise subprocess.TimeoutExpired(arguments, 30)
            if arguments[0] == 'maestro':
                executed.append(Path(arguments[-1]).stem)
                if executed[-1] == 'guest-setup':
                    return subprocess.CompletedProcess(arguments, 1)
                steps = json.loads(Path(arguments[-1]).read_text().split('---\n', 1)[1])
                self.assertEqual(list(steps[0]), ['runFlow'] if executed[-1] == 'original-1' else ['retry'])
                Path(arguments[arguments.index('--output') + 1]).write_text('<testsuite><testcase name="original"/></testsuite>')
            return subprocess.CompletedProcess(arguments, 0, stdout=b'')
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'flow.yaml'
            source.write_text('appId: example.generic\n---\n- assertVisible: generic\n')
            with patch.dict(os.environ, {'PRIVATE_GUEST_CONFIG_JSON': json.dumps(config), 'PRIVATE_SCENARIO_INDEX': '1'}, clear=True), patch('runner.fetch_private_sources', return_value=[source]), patch('runner.firebase_apk'), patch('runner.subprocess.run', side_effect=run):
                guest_verification(originals=True)
        self.assertEqual(executed, ['guest-setup', 'feature-prerequisite', 'original-1'])


    def test_case_role_snapshot_exports_only_approved_roles_and_enabled_state(self):
        xml = b'<hierarchy><node resource-id="private-id" enabled="true" bounds="[0,0][10,10]" text="private-content"/></hierarchy>'
        config = {'app_id': 'example.test', 'home_id': 'home', 'ready_control_id': 'ready',
                  'case_diagnostic_ids': {'fixture_1': 'private-id', 'unapproved-private-label': 'private-id'}}
        with patch('runner.subprocess.run') as command:
            command.return_value.stdout = xml
            result = observed_case_roles('emulator-test', config)
        self.assertEqual(result, 'fixture_1:enabled=True;area=True;viewport=unknown')
        self.assertNotIn('private', result)


    def test_home_readiness_changes_only_opted_in_visibility_not_feature_actions(self):
        source = "- extendedWaitUntil:\n    visible:\n      id: 'tiny-marker'\n    timeout: 90000\n- tapOn:\n    id: 'tiny-marker'\n- assertVisible:\n    id: feature-result\n"
        config = {'home_id': 'tiny-marker', 'ready_control_id': 'usable-control'}
        self.assertEqual(adapt_home_readiness(source, config), source)
        config['home_readiness_compatibility'] = True
        result = adapt_home_readiness(source, config)
        self.assertIn('id: "usable-control"\n      enabled: true\n    timeout: 90000', result)
        self.assertIn("- tapOn:\n    id: 'tiny-marker'", result)
        self.assertIn('id: feature-result', result)


    def test_auth_crosscheck_never_puts_credentials_in_process_arguments(self):
        with patch('runner.subprocess.run') as command:
            command.return_value.stdout = b'401'
            source_auth_crosscheck('https://api.bitbucket.org/2.0/example', 'secret-test-token', 'test@example.test')
            self.assertEqual(command.call_count, 2)
            for call in command.call_args_list:
                arguments = ' '.join(call.args[0])
                self.assertNotIn('secret-test-token', arguments)
                self.assertNotIn('test@example.test', arguments)
    def test_legacy_timed_hold_retains_duration_and_requires_same_overlay_visible(self):
        source = "- extendedWaitUntil:\n    visible:\n      id: 'test-overlay'\n    timeout: 5000\n\n- wait:\n    millis: 8000\n\n- tapOn: done\n"
        result = adapt_legacy_waits(source)
        self.assertIn('Date.now() + 8000', result)
        self.assertIn('Date.now() < output.legacyHoldUntil', result)
        self.assertIn('assertVisible:', result)
        self.assertIn('id: "test-overlay"', result)
        self.assertIn('- tapOn: done', result)
        with self.assertRaises(ValueError):
            adapt_legacy_waits('- wait:\n    millis: 8000\n')

    def test_personal_source_token_uses_basic_email_and_repository_token_keeps_bearer(self):
        with patch('runner.urllib.request.build_opener') as opener:
            private_open('https://api.bitbucket.org/2.0/example', 'test-token', 'test@example.test')
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header('Authorization'), 'Basic ' + base64.b64encode(b'test@example.test:test-token').decode())
            private_open('https://api.bitbucket.org/2.0/example', 'test-token')
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header('Authorization'), 'Bearer test-token')
            with self.assertRaises(ValueError):
                private_open('https://download.test/file', 'test-token', 'test@example.test')

    def test_failure_diagnostic_never_exports_selector_or_other_command_values(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'commands.json').write_text(json.dumps([{'command': {'assertConditionCommand': {'visible': {'idRegex': 'private-selector'}, 'private': 'private-secret'}}, 'metadata': {'status': 'FAILED', 'sequenceNumber': 4}}]))
            result = private_failure_labels(root, {'welcome_id': 'private-selector'})
            self.assertIn('welcome_id', result)
            self.assertNotIn('private-selector', result)
            self.assertNotIn('private-secret', result)

    def test_failure_diagnostic_exports_only_neutral_step_labels(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            records = [{'command': {'tapOnElement': {'selector': {'idRegex': 'private-selector'}, 'label': 'ck-07'}}, 'metadata': {'status': 'FAILED', 'sequenceNumber': 9}},
                       {'command': {'tapOnElement': {'selector': {'idRegex': 'x'}, 'label': 'private label text'}}, 'metadata': {'status': 'FAILED', 'sequenceNumber': 3}}]
            (root / 'commands.json').write_text(json.dumps(records))
            self.assertIn('; step=ck-07;', private_failure_labels(root, {}))
            records[0]['command']['tapOnElement']['label'] = 'private label text'
            (root / 'commands.json').write_text(json.dumps(records))
            result = private_failure_labels(root, {})
            self.assertIn('; step=unlabeled;', result)
            self.assertNotIn('private', result)
            records.append({'command': {'assertConditionCommand': {'label': 'ck-905', 'optional': True}}, 'metadata': {'status': 'WARNED', 'sequenceNumber': 20}})
            (root / 'commands.json').write_text(json.dumps(records))
            self.assertTrue(private_failure_labels(root, {}).endswith('; probes=ck-905'))

    def test_guest_requires_explicit_private_configuration_before_device_actions(self):
        with patch.dict(os.environ, {}, clear=True), patch('runner.subprocess.run') as command:
            with self.assertRaises(ValueError):
                guest_verification()
            command.assert_not_called()

    def test_originals_cannot_start_guest_without_private_source(self):
        config = dict.fromkeys(('app_id', 'welcome_id', 'guest_button_id', 'onboarding_skip_id', 'home_id', 'ready_control_id'), 'test-id')
        with patch.dict(os.environ, {'PRIVATE_GUEST_CONFIG_JSON': json.dumps(config)}, clear=True), patch('runner.firebase_apk') as apk, patch('runner.subprocess.run') as command:
            with self.assertRaises(ValueError):
                guest_verification(originals=True)
            apk.assert_not_called()
            command.assert_not_called()

    def test_source_download_requires_pinned_api_and_safe_yaml_path(self):
        commit = 'a' * 40
        with tempfile.TemporaryDirectory() as folder:
            for url, path in (
                ('https://other.test/src/' + commit + '/flow.yaml', 'flow.yaml'),
                ('https://api.bitbucket.org/2.0/repositories/test/repo/src/main/flow.yaml', 'flow.yaml'),
                ('https://api.bitbucket.org/2.0/repositories/test/repo/src/' + commit + '/flow.yaml', '../escape.yaml'),
            ):
                manifest = {'commit': commit, 'files': [{'url': url, 'path': path, 'sha256': 'b' * 64}]}
                with patch.dict(os.environ, {'PRIVATE_SOURCE_TOKEN': 'read-token', 'PRIVATE_SOURCE_MANIFEST_JSON': json.dumps(manifest)}, clear=True), patch('runner.download') as downloaded:
                    with self.assertRaises(ValueError):
                        fetch_private_sources(Path(folder))
                    downloaded.assert_not_called()

    def test_quota_project_and_bearer_stay_on_authenticated_api_request(self):
        with patch.dict(os.environ, {'FIREBASE_QUOTA_PROJECT': 'test-project'}, clear=True), patch('runner.urllib.request.build_opener') as opener:
            private_open('https://firebaseappdistribution.googleapis.com/v1/example', 'test-token')
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header('Authorization'), 'Bearer test-token')
            self.assertEqual(request.get_header('X-goog-user-project'), 'test-project')
            private_open('https://download.test/signed')
            request = opener.return_value.open.call_args.args[0]
            self.assertIsNone(request.get_header('Authorization'))
            self.assertIsNone(request.get_header('X-goog-user-project'))

    def test_startup_requires_private_app_and_ui_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                startup_only()

    def test_rejects_insecure_download_urls(self):
        for url in ('http://example.test/file', 'https://user:password@example.test/file', 'file:///tmp/file'):
            with self.assertRaises(ValueError):
                private_open(url, 'secret')

    def test_firebase_exact_release_and_no_bearer_on_binary_download(self):
        name = 'projects/123/apps/1:123:android:abc/releases/selected'
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'app.apk'
            def fake_download(url, destination, digest):
                self.assertEqual(url, 'https://download.test/signed')
                with zipfile.ZipFile(destination, 'w') as apk:
                    apk.writestr('lib/x86_64/libexample.so', b'native')
                    apk.writestr('assets/index.android.bundle', b'javascript')
            with patch.dict(os.environ, {'FIREBASE_RELEASE_NAME': name, 'FIREBASE_ACCESS_TOKEN': 'secret', 'PRIVATE_APK_SHA256': 'a' * 64}, clear=True):
                with patch('runner.private_open', return_value=io.BytesIO(json.dumps({'name': name, 'binaryDownloadUri': 'https://download.test/signed'}).encode())) as opened, patch('runner.download', side_effect=fake_download):
                    firebase_apk(target)
                    opened.assert_called_once_with('https://firebaseappdistribution.googleapis.com/v1/' + name, 'secret')
                with patch('runner.private_open', return_value=io.BytesIO(b'{"name":"wrong"}')), patch('runner.download') as downloaded:
                    with self.assertRaises(ValueError):
                        firebase_apk(target)
                    downloaded.assert_not_called()

    def test_firebase_rejects_arm_only_or_unbundled_apk(self):
        name = 'projects/123/apps/1:123:android:abc/releases/selected'
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'app.apk'
            for entries in (['lib/arm64-v8a/libexample.so', 'assets/index.android.bundle'], ['lib/x86_64/libexample.so']):
                def fake_download(url, destination, digest):
                    with zipfile.ZipFile(destination, 'w') as apk:
                        for entry in entries:
                            apk.writestr(entry, b'data')
                with patch.dict(os.environ, {'FIREBASE_RELEASE_NAME': name, 'FIREBASE_ACCESS_TOKEN': 'secret', 'PRIVATE_APK_SHA256': 'a' * 64}, clear=True), patch('runner.private_open', return_value=io.BytesIO(json.dumps({'name': name, 'binaryDownloadUri': 'https://download.test/signed'}).encode())), patch('runner.download', side_effect=fake_download):
                    with self.assertRaises(ValueError):
                        firebase_apk(target)

    def test_rejects_zero_skipped_failed_or_invalid_results(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.json'
            for value in (
                {'tests': 0, 'failures': 0, 'skipped': 0},
                {'tests': 2, 'failures': 1, 'skipped': 0},
                {'tests': 2, 'failures': 0, 'skipped': 1},
                {'tests': True, 'failures': 0, 'skipped': 0},
                {'tests': 1},
            ):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    validate_result(path)
            path.write_text('{"tests": 3, "failures": 0, "skipped": 0}')
            validate_result(path)

    def test_rejects_archive_traversal_and_symlinks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / 'bundle.zip'
            for name in ('../escape', '/absolute'):
                with zipfile.ZipFile(archive, 'w') as bundle:
                    bundle.writestr(name, 'blocked')
                with self.assertRaises(ValueError):
                    unpack(archive, root / 'output')
            with zipfile.ZipFile(archive, 'w') as bundle:
                link = zipfile.ZipInfo('link')
                link.external_attr = 0o120777 << 16
                bundle.writestr(link, '../escape')
            with self.assertRaises(ValueError):
                unpack(archive, root / 'output')

    def test_requires_entrypoint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with zipfile.ZipFile(root / 'bundle.zip', 'w') as bundle:
                bundle.writestr('readme.txt', 'no executable')
            with self.assertRaises(ValueError):
                unpack(root / 'bundle.zip', root / 'output')


if __name__ == '__main__':
    unittest.main()
