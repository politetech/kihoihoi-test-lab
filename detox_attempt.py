"""Rule-based class of one failed Detox attempt: a test result, or lost to the runner or the emulator.

Runs on the shard runner next to the private Detox log and prints one neutral line,
`<class> <reason>`, for the case runner to record:

  fail -              the app or the test failed: always counted (the default whenever unsure)
  infra launch        the APK did not install or Detox could not reach its server before any ck step
  emulator device     the emulator went offline, lost boot_completed or died during the attempt
  emulator anr        a render-thread ANR on a starved emulator during a chat send (see below)
  emulator system-anr a system process (launcher, system UI) stopped responding and the attempt failed
                      before any ck step, while the app itself neither crashed nor stopped responding

Only neutral evidence is read: fixed Detox log patterns, timestamps, the neutral [turn] marker of
the conversation test, the emulator's process and crash state, its `am_anr` events and whether the
device log (logcat) shows an app error (JavaScript exception, fatal exception or the app's process
death). Nothing of the
log is printed. Every emulator rule also requires that the app did not die or throw: an app crash,
a JavaScript exception or a lost Detox connection to the app always stays `fail`.

`emulator anr` needs all of:
  * the attempt failed at the send step of a conversation turn (`[turn] n=N status=send-failed s=S`
    and the failing label ck-8N1);
  * Detox reported "Application nonresponsiveness detected!" between S + 30 s before that turn
    ended and its end, with the main thread in HardwareRenderer.nSyncAndDrawFrame/nSetStopped
    (the frame never reached the screen: the software-GPU emulator ran out of CPU);
  * the emulator has at most 2 cores (the mid tier);
  * the app process is still alive, the crash buffer is empty, the device log has no app error and the
    Detox log has no crash, JavaScript exception or lost app connection.

An attempt that never finished (the job hit its timeout while it ran) is read with --unfinished:
`fail <step>` when its Detox log already shows a ck failure, an app death or a Detox test timeout
(Jest can hang after the app died, run 48733316610), else `emulator timeout`.

  python3 detox_attempt.py --log detox.log --device-ok yes --app-alive yes --crash no --app-error no \
      --cores 2 [--events events.txt --app-pkg <package>]
  python3 detox_attempt.py --log detox.log --unfinished
"""
import argparse
import re
import sys

# The app died or threw: never an emulator loss.
APP_DEATH = re.compile(r"App has crashed|has crashed|Detox can't seem to connect to the test app|JavascriptException"
                       r"|FATAL EXCEPTION|createHeadLookAtState|Process [^\n]{0,80} has died")
# Lost before any ck step on install or Detox-server connection (unchanged from the INFRA rule).
LAUNCH = re.compile(r'INSTALL_FAILED_[A-Z_]+|ECONNREFUSED|socket hang up')
ANR = 'Application nonresponsiveness detected!'
RENDER_FRAME = re.compile(r'^\s*at android\.graphics\.HardwareRenderer\.(nSyncAndDrawFrame|nSetStopped)\(')
TIME = re.compile(r'^(\d\d):(\d\d):(\d\d)\.\d+ ')
SEND_FAILED = re.compile(r'\[turn\] n=([1-9]) status=send-failed s=([0-9]{1,4})')
MAX_CORES = 2
SLACK_S = 30


def _secs(line):
    m = TIME.match(line)
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def first_label(text):
    m = re.search(r'\[(ck-[0-9]+)', text)
    return m[1] if m else ''


def render_anrs(lines):
    """Timestamps of Detox ANR reports whose first main-thread frame is the render sync."""
    out = []
    for i, line in enumerate(lines):
        if ANR not in line:
            continue
        t = _secs(line)
        frame = next((x for x in lines[i + 1:i + 10] if x.lstrip().startswith('at ')), '')
        if t is not None and RENDER_FRAME.match(frame):
            out.append(t)
    return out


def send_anr(text):
    """True when a render-thread ANR fell inside the failed send of the turn the test failed at."""
    lines = text.splitlines()
    label = first_label(text)
    for i in range(len(lines) - 1, -1, -1):
        m = SEND_FAILED.search(lines[i])
        if not m:
            continue
        end = _secs(lines[i])
        if end is None or label != f'ck-8{m[1]}1':
            return False
        start = end - int(m[2]) - SLACK_S
        return any(start <= t <= end or start <= t + 86400 <= end for t in render_anrs(lines))
    return False


def anr_packages(events):
    """Process names of `am_anr` events: am_anr: [user,pid,package,flags,reason]."""
    return [m[1] for m in re.finditer(r'am_anr\s*:?\s*\[\d+,\d+,([A-Za-z0-9_.:]+),', events or '')]


def classify_attempt(text, device_ok=True, app_alive=True, crash=False, cores=0, events='', app_pkg='', app_error=False):
    """(class, reason) of a failed attempt; see the module docstring."""
    label = first_label(text)
    if not device_ok:
        return 'emulator', 'device'
    if not label and LAUNCH.search(text):
        return 'infra', 'launch'
    if crash or app_error or not app_alive or APP_DEATH.search(text):
        return 'fail', '-'
    if 0 < cores <= MAX_CORES and send_anr(text):
        return 'emulator', 'anr'
    pkgs = anr_packages(events)
    app_anr = bool(app_pkg) and any(p == app_pkg or p.startswith(app_pkg + ':') for p in pkgs)
    if not label and app_pkg and not app_anr and any(p != app_pkg for p in pkgs):
        return 'emulator', 'system-anr'
    return 'fail', '-'


TEST_TIMEOUT = re.compile(r'Exceeded timeout of [0-9]+ ms for a test')


def unfinished_attempt(text):
    """(class, step) of an attempt stopped by the job timeout: a test result if its log already has one."""
    label = first_label(text)
    if label:
        return 'fail', label
    if APP_DEATH.search(text) or TEST_TIMEOUT.search(text):
        return 'fail', 'unlabeled'
    return 'emulator', 'timeout'


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--log', required=True)
    p.add_argument('--device-ok', default='yes')
    p.add_argument('--app-alive', default='yes')
    p.add_argument('--crash', default='no')
    p.add_argument('--app-error', default='no')
    p.add_argument('--cores', default='0')
    p.add_argument('--events', default='')
    p.add_argument('--app-pkg', default='')
    p.add_argument('--unfinished', action='store_true')
    a = p.parse_args(argv)

    def read(path):
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                return f.read(32 << 20)
        except OSError:
            return ''
    if a.unfinished:
        print(*unfinished_attempt(read(a.log)))
        return 0
    cores = int(a.cores) if re.fullmatch(r'[0-9]{1,2}', a.cores) else 0
    cls, reason = classify_attempt(read(a.log), a.device_ok == 'yes', a.app_alive == 'yes', a.crash == 'yes', cores,
                                   read(a.events) if a.events else '', a.app_pkg, a.app_error != 'no')
    print(cls, reason)
    return 0


if __name__ == '__main__':
    sys.exit(main())
