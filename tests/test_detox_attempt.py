import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

from detox_attempt import anr_packages, classify_attempt, main, send_anr, unfinished_attempt

RENDER = ('{t} detox[1] i Application nonresponsiveness detected!\n'
          'On Android, this could imply an ANR alert, which evidently causes tests to fail.\n'
          'com.github.anrwatchdog.ANRError: Application Not Responding for at least 5000 ms.\n'
          'Caused by: com.github.anrwatchdog.ANRError$$$_Thread: main (state = RUNNABLE)\n'
          '\tat android.graphics.HardwareRenderer.{frame}(Native Method)\n'
          '\tat android.view.ViewRootImpl.draw(ViewRootImpl.java:4939)\n')
OTHER_ANR = RENDER.replace('android.graphics.HardwareRenderer.{frame}', 'com.facebook.react.bridge.Foo.{frame}')


def log(anr_at='10:00:40.000', frame='nSyncAndDrawFrame', turn=1, status='send-failed', secs=40,
        label=None, extra='', template=RENDER):
    """A synthetic attempt: voice connected, an optional ANR, then the failing turn at 10:01:00."""
    out = '10:00:00.000 detox[1] i [phase] voice-connected t=300\n'
    if anr_at:
        out += template.format(t=anr_at, frame=frame)
    out += f'10:01:00.000 detox[1] i [turn] n={turn} status={status} s={secs} bubbles=0\n'
    out += extra
    out += f'    [{label or f"ck-8{turn}1"}] turn {turn} {status} after {secs} s\n'
    return out


class SendAnrTests(unittest.TestCase):
    def test_render_anr_during_send_on_two_cores_is_emulator(self):
        self.assertEqual(classify_attempt(log(), cores=2), ('emulator', 'anr'))
        self.assertEqual(classify_attempt(log(frame='nSetStopped'), cores=2), ('emulator', 'anr'))

    def test_window_is_send_seconds_plus_slack(self):
        self.assertTrue(send_anr(log(anr_at='09:59:50.000', secs=40)))   # 70 s before the end: inside
        self.assertFalse(send_anr(log(anr_at='09:59:49.000', secs=40)))  # 71 s: outside
        self.assertFalse(send_anr(log(anr_at='10:01:05.000')))           # after the turn ended

    def test_stays_fail_when_unsure(self):
        cases = {
            'three cores': (log(), dict(cores=3)),
            'unknown cores': (log(), dict(cores=0)),
            'no ANR': (log(anr_at=None), dict(cores=2)),
            'ANR outside the send': (log(anr_at='09:50:00.000'), dict(cores=2)),
            'ANR not in the renderer': (log(template=OTHER_ANR), dict(cores=2)),
            'no reply (staging)': (log(status='no-reply', label='ck-812'), dict(cores=2)),
            'disconnected (staging)': (log(status='disconnected', label='ck-813'), dict(cores=2)),
            'label of another turn': (log(label='ck-821'), dict(cores=2)),
            'app process died': (log(), dict(cores=2, app_alive=False)),
            'crash buffer': (log(), dict(cores=2, crash=True)),
            'app error in the device log': (log(), dict(cores=2, app_error=True)),
            'JS exception': (log(extra='com.facebook.react.common.JavascriptException: x\n'), dict(cores=2)),
            'worklet error': (log(extra='Error: createHeadLookAtState failed\n'), dict(cores=2)),
            'app lost': (log(extra="Detox can't seem to connect to the test app(s)!\n"), dict(cores=2)),
            'app crashed': (log(extra='The app has crashed, see the details below\n'), dict(cores=2)),
            'non-chat failure': ('    [ck-23] inventory step failed\n', dict(cores=2)),
            'unlabeled timeout': ('Exceeded timeout of 1800000 ms for a test.\n', dict(cores=2)),
        }
        for name, (text, kw) in cases.items():
            with self.subTest(name):
                self.assertEqual(classify_attempt(text, **kw), ('fail', '-'))


class OtherRuleTests(unittest.TestCase):
    def test_device_lost_is_emulator_even_after_a_ck_step(self):
        self.assertEqual(classify_attempt("adb: device 'emulator-5554' not found\n", device_ok=False), ('emulator', 'device'))
        self.assertEqual(classify_attempt('    [ck-23] x\n', device_ok=False, app_alive=False), ('emulator', 'device'))

    def test_launch_failure_before_any_step_stays_infra(self):
        self.assertEqual(classify_attempt('Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]\n'), ('infra', 'launch'))
        self.assertEqual(classify_attempt('    [ck-02] x\nECONNREFUSED\n'), ('fail', '-'))

    def test_system_anr_before_any_step(self):
        events = ('12-11 10:00:01.000  1000   600   700 I am_anr  : [0,1234,com.android.systemui,1,Input dispatching]\n')
        app = 'org.example.app'
        self.assertEqual(anr_packages(events), ['com.android.systemui'])
        self.assertEqual(classify_attempt('timeout\n', events=events, app_pkg=app), ('emulator', 'system-anr'))
        # after a ck step, with the app's own ANR, or without the app's package: a test result
        self.assertEqual(classify_attempt('    [ck-05] x\n', events=events, app_pkg=app), ('fail', '-'))
        both = events + events.replace('com.android.systemui', app)
        self.assertEqual(classify_attempt('timeout\n', events=both, app_pkg=app), ('fail', '-'))
        self.assertEqual(classify_attempt('timeout\n', events=events), ('fail', '-'))
        self.assertEqual(classify_attempt('timeout\n', events=events, app_pkg=app, app_alive=False), ('fail', '-'))

    def test_cli_prints_only_class_and_reason(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'detox.log')
            with open(path, 'w') as f:
                f.write(log())
            out = StringIO()
            with redirect_stdout(out):
                main(['--log', path, '--cores', '2'])
            self.assertEqual(out.getvalue(), 'emulator anr\n')
            out = StringIO()
            with redirect_stdout(out):
                main(['--log', path, '--cores', '2', '--app-error', 'yes'])
            self.assertEqual(out.getvalue(), 'fail -\n')
            out = StringIO()
            with redirect_stdout(out):
                main(['--log', os.path.join(d, 'missing.log'), '--cores', 'x'])
            self.assertEqual(out.getvalue(), 'fail -\n')


class UnfinishedAttemptTests(unittest.TestCase):
    def test_timeout_with_no_test_result_is_emulator(self):
        self.assertEqual(unfinished_attempt(''), ('emulator', 'timeout'))
        self.assertEqual(unfinished_attempt('10:00:00.000 detox[1] i [phase] launch\n'), ('emulator', 'timeout'))

    def test_timeout_after_a_test_result_stays_fail(self):
        # Run 48733316610: the app died at ck-80, Jest hung and the job hit its timeout.
        died = "    [ck-80] home lost\nDetox can't seem to connect to the test app(s)!\n"
        self.assertEqual(unfinished_attempt(died), ('fail', 'ck-80'))
        self.assertEqual(unfinished_attempt("Detox can't seem to connect to the test app(s)!\n"), ('fail', 'unlabeled'))
        self.assertEqual(unfinished_attempt('Exceeded timeout of 1800000 ms for a test.\n'), ('fail', 'unlabeled'))
        self.assertEqual(unfinished_attempt('com.facebook.react.common.JavascriptException: x\n'), ('fail', 'unlabeled'))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'detox.log')
            with open(path, 'w') as f:
                f.write('    [ck-80] x\n')
            for args, want in ((['--log', path, '--unfinished'], 'fail ck-80\n'),
                               (['--log', os.path.join(d, 'missing.log'), '--unfinished'], 'emulator timeout\n')):
                out = StringIO()
                with redirect_stdout(out):
                    main(args)
                self.assertEqual(out.getvalue(), want)


if __name__ == '__main__':
    unittest.main()
